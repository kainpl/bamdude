"""What a switched-off printer holds — so the auto-queue wakes only one that can
run the job (upstream dd50c51c, #2876).

The wake step used to choose by model alone: with every matching printer off it
switched on the first one with an Auto On plug, and only once that printer
reported did routing read what it had loaded — a job for a colour at the far
end of the farm woke every earlier printer in turn, each left running until its
own auto-off.

What an off printer holds is readable while it is off (the owner's ruling,
2026-09-26):

- a slot bound to a spool — BamDude's or Spoolman's — is that spool, as every
  type the assign path can have written for it (``tray_types_written_for``;
  the material column alone is not what the slot says). The assigned inventory
  is the truth, and it outlives a restart;
- an unbound slot is what the printer last reported in this process
  (``printer_manager.last_tray_reading``): its configured type and colour, or
  nothing routing could use;
- with no reading at all a holder is UNKNOWN, and so is a slot whose spool
  could not be read (Spoolman down). Never having heard is not the same as
  nothing being loaded.

:func:`offline_shortfall` passes a printer over only when every holder the job
may draw from is known and no known source gives a channel its material (the
routing equivalences) or its forced colour.

The step refuses only what routing would surely refuse. :func:`offline_nozzle_mismatch`
(G01·П1 §12, upstream fe23f3eac) passes a printer over when a channel's side has a
KNOWN nozzle diameter — what this process last heard while it holds the printer's
client — other than the one the file was cut for. A side or diameter not heard, a
printer heard by no client (a restart), a file whose mapping cannot be read and a
rack (H2C, a direct rack) wake it as before. Profile ids, FTS and distinct sources
are left to routing once the printer is up: a wrong "no" here would strand the job
with nothing ever switched on for it.

A bound AMS spool on a printer told a canonical colour (backup-compatibility)
satisfies a forced colour by that colour too — the owner's rule for routing
(2026-09-30), so a wake never refuses what routing would accept.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace

from backend.app.services.ams_advertised_overlay import slot_key
from backend.app.services.filament_routing import (
    RoutingPolicy,
    _required_diameter,
    channel_colour,
    effective_slots,
    filament_refusal,
    normalized_color,
    slot_nozzle,
)
from backend.app.utils.color_utils import forced_colors_match
from backend.app.utils.filament_types import SUPPORT_SLOT_TYPES, filament_types_compatible, routing_filament_type
from backend.app.utils.printer_models import is_nozzle_rack_model
from backend.app.utils.tray_ids import external_slot_index, is_external_id

logger = logging.getLogger(__name__)

#: A bound slot: every type it can show for its spool, and the spool's colour.
#: ``None`` in the map means the slot has a spool nobody could read.
BoundSpool = tuple[tuple[str, ...], str | None]

_KINDS = {"auto": ("ams", "external"), "ams_only": ("ams",), "external_only": ("external",)}

# Assignments key the external holder as ams_id 255, tray 0/1 (a direct rack's
# inputs 2-8); the printer reports it as vt_tray 254/255 (247-253) —
# utils/tray_ids.external_slot_index.
_EXTERNAL_AMS_ID = 255


@dataclass(frozen=True)
class OfflineSource:
    kind: str
    material: str
    color: str | None
    #: The canonical colour the printer is told for a bound AMS spool
    #: (backup-compatibility), which a forced colour may read (spec П3).
    declared_color: str | None = None


@dataclass(frozen=True)
class OfflineFeed:
    sources: tuple[OfflineSource, ...] = ()
    #: Every AMS slot is accounted for — bound and read, or in a reading.
    ams_known: bool = False
    #: The same for the external holder(s).
    external_known: bool = False
    #: The diameters each extruder (MQTT number) last reported, from the feed snapshot of
    #: the client this process holds; empty with no client or one not heard yet.
    nozzle_diameters: dict[int, tuple[float, ...]] = field(default_factory=dict)
    #: A nozzle rack (H2C) or a direct rack: its nozzles are not judged here.
    rack: bool = False

    def known(self, kind: str) -> bool:
        return self.ams_known if kind == "ams" else self.external_known


def _integer(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _reported_slots(reading: dict) -> dict[tuple[int, int], tuple[str, dict]]:
    """``{assignment key: (kind, tray)}`` for every slot the reading names."""
    slots: dict[tuple[int, int], tuple[str, dict]] = {}
    for unit in reading.get("ams") or []:
        uid = _integer(unit.get("id")) if isinstance(unit, dict) else None
        if uid is None:
            continue
        for tray in unit.get("tray") or []:
            tid = _integer(tray.get("id")) if isinstance(tray, dict) else None
            if tid is not None:
                slots[slot_key(uid, tid)] = ("ams", tray)
    for tray in reading.get("vt_tray") or []:
        tid = _integer(tray.get("id")) if isinstance(tray, dict) else None
        if tid is not None and is_external_id(tid):
            slots[(_EXTERNAL_AMS_ID, external_slot_index(tid))] = ("external", tray)
    return slots


def rfid_slots(reading: dict) -> frozenset[tuple[int, int]]:
    """AMS slots whose last reading carries a valid RFID tag.

    The backup-compatibility projection never masks those
    (``ams_backup_compatibility.slot_is_rfid``), so the wake step must not give
    them the declared colour either.
    """
    from backend.app.services.ams_backup_compatibility import slot_is_rfid

    return frozenset(
        key
        for key, (kind, tray) in _reported_slots(reading).items()
        if kind == "ams" and slot_is_rfid(tray, None, None)
    )


def feed_from(
    reading: dict,
    bound: dict[tuple[int, int], BoundSpool | None],
    *,
    declared_color: str | None = None,
    rfid_keys: frozenset[tuple[int, int]] = frozenset(),
) -> OfflineFeed:
    """Combine the assigned inventory with the last reading — see the module.

    ``declared_color`` is the printer's backup-compatibility canonical colour,
    when its policy advertises one: a bound AMS spool carries it beside its own,
    unless its slot is an RFID one (``rfid_keys``), which is never masked.
    """
    reported = _reported_slots(reading)
    ams_known = isinstance(reading.get("ams"), list)
    external_known = isinstance(reading.get("vt_tray"), list)
    sources: list[OfflineSource] = []

    def kind_of(key: tuple[int, int]) -> str:
        return "external" if key[0] == _EXTERNAL_AMS_ID else "ams"

    for key in sorted(set(reported) | set(bound)):
        kind = kind_of(key)
        if key in bound:
            spool = bound[key]
            if spool is None:
                if kind == "ams":
                    ams_known = False
                else:
                    external_known = False
                continue
            materials, color = spool
            declared = declared_color if kind == "ams" and key not in rfid_keys else None
            for material in dict.fromkeys(m for m in materials if m):
                sources.append(OfflineSource(kind, material, color, declared))
            continue
        tray = reported[key][1]
        if tray.get("tray_type"):
            slot_type = routing_filament_type(tray["tray_type"], tray.get("tray_info_idx"))
            sources.append(OfflineSource(kind, slot_type, tray.get("tray_color") or None))
    return OfflineFeed(tuple(sources), ams_known, external_known)


def offline_shortfall(requirements, policy: RoutingPolicy, feed: OfflineFeed, *, filament_scope) -> list[dict]:
    """The channels no known source of this off printer can supply.

    ``[]`` means it cannot be ruled out — including every case this cannot
    judge. Each entry is ``{"slot": channel, "wanted": "TYPE"}`` plus a strict channel's colour
    (``filament_routing.channel_colour``).

    ``filament_scope`` — the job author's (N52 §6.4; no default). A channel it does not allow
    rules the printer out whatever it holds (the entry carries ``not_allowed``); a holder is
    judged by its material alone (``may_allow_material``) — an off printer's holders carry no
    filament id, and a wrong «no» here would only leave a printer asleep that could print.
    """
    if requirements.status != "ok":
        return []
    refused = filament_refusal(requirements, policy, filament_scope=filament_scope)
    if refused is not None:
        return [{"slot": refused.params["slot"], "wanted": refused.params["filament"], "not_allowed": True}]
    if policy.review_required or policy.mode == "pinned":
        return []
    slots = effective_slots(requirements, policy)
    kinds = _KINDS.get(policy.feed_policy, _KINDS["auto"])
    if slots is None or not all(feed.known(kind) for kind in kinds):
        return []
    usable = [s for s in feed.sources if s.kind in kinds]
    missing: list[dict] = []
    for slot in slots:
        target_color = normalized_color(slot.get("color"))
        if slot["strict"] and target_color is None:
            continue  # routing cannot judge this channel either
        if any(
            filament_types_compatible(source.material, slot["type"])
            and filament_scope.may_allow_material(source.material)
            and (
                not slot["strict"]
                or any(forced_colors_match(target_color, c) for c in (source.color, source.declared_color))
            )
            for source in usable
        ):
            continue
        missing.append({"slot": slot["slot_id"], "wanted": slot["type"], **channel_colour(slot)})
    return missing


def offline_nozzle_mismatch(requirements, feed: OfflineFeed) -> dict | None:
    """The first channel whose side's KNOWN nozzle diameter is not the one the file was cut for.

    ``{"slot": channel, "nozzle": MQTT extruder, "wanted": diameter}``, else ``None`` — also for
    whatever this cannot know (see the module): routing's own reader (``_required_diameter``,
    ``slot_nozzle``) on routing's own comparison, only where both sides are known.
    """
    if feed.rack or not feed.nozzle_diameters or requirements.status != "ok":
        return None
    for slot in requirements.used_filaments:
        nozzle = slot_nozzle(slot)
        wanted = _required_diameter(requirements, nozzle)
        if wanted is None or wanted < 0:
            continue  # no diameter, or a side the file's map does not name
        installed = feed.nozzle_diameters.get(nozzle)
        if installed and wanted not in installed:
            return {"slot": slot["slot_id"], "nozzle": nozzle, "wanted": wanted}
    return None


async def _is_spoolman_mode(db) -> bool:
    from backend.app.api.routes.settings import get_setting

    try:
        value = await get_setting(db, "spoolman_enabled")
    except Exception:  # noqa: BLE001
        return False
    return bool(value) and str(value).lower() == "true"


async def _bound_internal(db, printer_id: int) -> dict[tuple[int, int], BoundSpool | None]:
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from backend.app.api.routes.inventory import tray_types_written_for
    from backend.app.models.spool_assignment import SpoolAssignment

    rows = (
        (
            await db.execute(
                select(SpoolAssignment)
                .options(selectinload(SpoolAssignment.spool))
                .where(SpoolAssignment.printer_id == printer_id)
            )
        )
        .scalars()
        .all()
    )
    bound: dict[tuple[int, int], BoundSpool | None] = {}
    for row in rows:
        key = slot_key(row.ams_id, row.tray_id)
        if row.spool is None:
            bound[key] = None
            continue
        try:
            written = await tray_types_written_for(
                db,
                row.spool,
                printer_id,
                row.ams_id,
                row.tray_id,
                preset_owner_identity=row.preset_owner_identity,
                for_routing=True,
            )
        except Exception:  # noqa: BLE001 — a lookup failure is "unknown", never "empty"
            logger.debug("offline feed: slot plan for spool %s failed", row.spool_id, exc_info=True)
            written = {(row.spool.material or "").upper()}
        bound[key] = (tuple(sorted(written)), row.spool.rgba)
    return bound


async def _bound_spoolman(db, printer_id: int) -> dict[tuple[int, int], BoundSpool | None]:
    from sqlalchemy import select

    from backend.app.api.routes._spoolman_helpers import _map_spoolman_spool
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
    from backend.app.services import spoolman_spool_identity
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.slot_assignment import build_slot_assignment
    from backend.app.services.spoolman import get_spoolman_client
    from backend.app.services.spoolman_kprofile_link import resolve_spoolman_slot_kprofile
    from backend.app.utils.filament_catalog import family_for_material, material_type
    from backend.app.utils.slot_nozzle import slot_nozzle

    rows = (
        (await db.execute(select(SpoolmanSlotAssignment).where(SpoolmanSlotAssignment.printer_id == printer_id)))
        .scalars()
        .all()
    )
    if not rows:
        return {}
    client = await get_spoolman_client()
    bound: dict[tuple[int, int], BoundSpool | None] = {}
    for row in rows:
        key = slot_key(row.ams_id, row.tray_id)
        try:
            raw = await client.get_spool(row.spoolman_spool_id)
            mapped = _map_spoolman_spool(raw)
        except Exception:  # noqa: BLE001 — unreadable is unknown, not absent
            bound[key] = None
            continue
        # The spool the number names now must be the bound one (m266): another spool's
        # stamp tells nothing about what is in the slot — unknown, not that spool.
        if spoolman_spool_identity.verdict(row.spool_registered, raw) == spoolman_spool_identity.OTHER:
            bound[key] = None
            continue
        material = (mapped.get("material") or "").strip()
        # The type the slot plan writes for a spool without a family — the
        # same answer the Spoolman assign path gets (slot_assignment._stand_in).
        family = family_for_material(material)
        base_type = material_type(material) or ""
        written = {material, base_type, (family.filament_type if family else "") or ""}
        if (
            base_type in {"PLA", "PA", "ABS"}
            or material.upper() in SUPPORT_SLOT_TYPES | {"ABS-S"}
            or "support" in material.casefold()
        ):
            state = printer_manager.get_status(printer_id)
            nozzle = slot_nozzle(state, row.ams_id, row.tray_id)
            calibration = await resolve_spoolman_slot_kprofile(
                db,
                printer_id=printer_id,
                spoolman_spool_id=row.spoolman_spool_id,
                spool_registered=spoolman_spool_identity.stamp_of(raw) or row.spool_registered,
                nozzle_diameter=nozzle.diameter_float,
                slot_extruder=nozzle.extruder,
                nozzle_flow=nozzle.flow,
            )
            try:
                plan = await build_slot_assignment(
                    db,
                    family_id=calibration.filament_id if calibration else None,
                    stored_preset=mapped.get("slicer_filament"),
                    material_override=material,
                    supports_user_preset=bool(getattr(state, "support_user_preset", False)),
                    printer_model=printer_manager.get_model(printer_id),
                    nozzle_diameter=nozzle.diameter,
                )
            except ValueError:
                bound[key] = None
                continue
            routing_type = routing_filament_type(plan.tray_type, plan.tray_info_idx)
            if routing_type in SUPPORT_SLOT_TYPES or routing_type != plan.tray_type:
                written = {routing_type}
        bound[key] = (tuple(sorted(w.upper() for w in written if w)), mapped.get("rgba"))
    return bound


async def read_offline_feed(db, printer_id: int) -> OfflineFeed:
    """The assigned inventory of either backend, over the printer's last reading."""
    from backend.app.services.printer_manager import printer_manager

    nozzles: dict = {}
    rack = False
    try:
        snapshot = printer_manager.get_feed_snapshot(printer_id)
        nozzles = dict(snapshot.nozzle_diameters)
        rack = bool(snapshot.direct_rack) or is_nozzle_rack_model(snapshot.model)
    except Exception:  # noqa: BLE001 — nozzles not read are not known
        logger.debug("offline feed: nozzles of printer %s unreadable", printer_id, exc_info=True)
    try:
        if await _is_spoolman_mode(db):
            bound = await _bound_spoolman(db, printer_id)
        else:
            bound = await _bound_internal(db, printer_id)
    except Exception:  # noqa: BLE001 — never let this decide "cannot print"
        logger.warning("offline feed: assignments of printer %s unreadable", printer_id, exc_info=True)
        return OfflineFeed(nozzle_diameters=nozzles, rack=rack)
    declared = None
    try:
        from backend.app.models.printer import Printer
        from backend.app.services.ams_backup_compatibility import BackupCompatibilityPolicy

        printer = await db.get(Printer, printer_id)
        policy = BackupCompatibilityPolicy.from_printer(printer) if printer else None
        if policy is not None and policy.normalize_color:
            declared = policy.canonical_color_rgba
    except Exception:  # noqa: BLE001 — a declaration we cannot read declares nothing
        logger.debug("offline feed: backup policy of printer %s unreadable", printer_id, exc_info=True)
    reading = printer_manager.last_tray_reading(printer_id)
    feed = feed_from(reading, bound, declared_color=declared, rfid_keys=rfid_slots(reading))
    return replace(feed, nozzle_diameters=nozzles, rack=rack)


class OfflineFeedCache:
    """One read per printer per scheduler pass — the matcher's reason and the
    wake step ask about the same printers, and a Spoolman read is a request."""

    def __init__(self) -> None:
        self._feeds: dict[int, OfflineFeed] = {}

    async def get(self, db, printer_id: int) -> OfflineFeed:
        if printer_id not in self._feeds:
            self._feeds[printer_id] = await read_offline_feed(db, printer_id)
        return self._feeds[printer_id]
