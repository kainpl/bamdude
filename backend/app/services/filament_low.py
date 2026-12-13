"""``filament_low`` for the spools usage tracking cannot see: Spoolman-bound slots.

``usage_tracker._warn_if_low_stock`` has fired ``filament_low`` for every spool
bound to BamDude's own inventory since m117 — right after each consumption
write, against the spool's own override or the global ``low_stock_threshold``,
with the persisted ``Spool.low_stock_notified`` memory. A **Spoolman-bound**
slot never reaches it: there is no ``Spool`` row, so no ``weight_used`` write
ever happens here. This module covers that slot, from ``on_ams_change``,
against the SAME global threshold — one setting, Settings → Inventory — so the
notification can never disagree with what the Inventory page calls low.
BamDude-bound slots are skipped here on purpose: two announcers for one spool
would be the flood m117 exists to prevent.

⚠️ **The printer's own counter is never a source (ruling 2026-09-17).** The
first version of this module read the tray's ``remain`` for a slot with no
inventory binding. A spool without an RFID tag — every third-party spool, and
everything on the external holder, which has no reader at all — reports
``remain: 0``, and read as a percent it announced "0 %" for the external slot
of every printer on the farm after every restart (14 rows in two bursts of 7,
each printer's slot within ten seconds of connecting, with filament on every
one of them). Zero is the firmware's "nothing to say", not a measurement
(``utils/filament_remaining``), and a tag can be missing inside an AMS just as
well. What BamDude knows about a slot is what is ASSIGNED to it: BamDude's own
spool, or Spoolman's. An unbound slot is unknown, and unknown is silent.

**Remaining** is what prefer-lowest reads (#1508), not a second figure: Spoolman
``remaining_weight`` over ``initial_weight`` via the scheduler's
``_build_inventory_remain_overrides`` + ``_inventory_label_weights``.

**One announcement per spool per slot**: the event fires when a slot crosses
below the threshold and is re-armed when the tray identity changes (a new spool
went in), the binding goes away, or remaining climbs back to threshold +
``HYSTERESIS``. The memory is kept with the printer record
(``printers.filament_low_announced``, m298, upstream #3877), as the bound
spools' is (``spools.low_stock_notified``, m117): a restart used to announce
every slot that was still low once more, on every printer, at its first AMS
frame. It is read once per printer before its first check and written only when
it changes, under the record's life (``printer_manager.hold_record``); a read or
write that fails is logged, and the announcement still goes out.

⚠️ Not ``filament_deficit``. That event compares ONE job with what is in the
slot; this one is a threshold on the spool, regardless of any job.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.services.auto_queue_ams import build_loaded_filaments
from backend.app.services.filament_deficit import _slot_label
from backend.app.services.usage_tracker import _global_low_stock_threshold

logger = logging.getLogger(__name__)

#: Percent points ABOVE the threshold a slot must climb back to before it can
#: announce again — a spool hovering at the line must not fire on every sync.
HYSTERESIS = 5.0

#: ``(printer_id, global_tray_id) -> tray identity`` of the spool already announced.
_announced: dict[tuple[int, int], str] = {}

#: ``printer_id -> {global tray id: identity}`` as last read from or written to the printer's record;
#: a printer absent here has not been read yet.
_stored: dict[int, dict[str, str]] = {}


@dataclass(frozen=True)
class LowSlot:
    global_tray_id: int
    label: str
    percent: int
    color: str | None


async def read_threshold(db: AsyncSession) -> float:
    """The inventory's global low-stock threshold (percent), clamped to 0..100.
    0 disables the event — the Inventory page's own setting never allows it,
    but a hand-edited row must not fire on everything."""
    try:
        return max(0.0, min(100.0, float(await _global_low_stock_threshold(db))))
    except (TypeError, ValueError):
        return 0.0


def _identity(f: dict) -> str:
    """What makes this tray THIS spool: the RFID uuid when the printer has one,
    else the material and colour the slot reports. Identity, not quantity —
    the one thing the tray is trusted for here."""
    for key in ("tray_uuid", "tag_uid"):
        v = f.get(key)
        if v and str(v).strip("0"):
            return f"{key}:{v}"
    return f"{f.get('type') or ''}|{f.get('color') or ''}"


async def _bindings(
    db: AsyncSession, printer_id: int, loaded: list[dict]
) -> tuple[bool, dict[int, float], dict[int, float]]:
    """``(spoolman_mode, remaining_grams_by_gtid, label_grams_by_gtid)`` for the
    slots bound to an inventory spool — the binding prefer-lowest reads."""
    from backend.app.services.print_scheduler import scheduler

    grams = await scheduler._build_inventory_remain_overrides(db, printer_id, loaded)
    if not grams:
        return False, {}, {}
    spoolman = await scheduler._is_spoolman_mode(db)
    labels = await scheduler._inventory_label_weights(db, printer_id, loaded) if spoolman else {}
    return spoolman, grams, labels


def _percent(remaining: float, label: float | None) -> int | None:
    """Remaining over the spool's initial weight, or None without a weight to
    divide by — a figure nobody can compare with a threshold is no figure."""
    if not label or label <= 0:
        return None
    return max(0, min(100, round(remaining / label * 100)))


async def evaluate(db: AsyncSession, printer_id: int, status) -> list[LowSlot]:
    """Decide which slots of this printer cross the threshold now, and remember them.

    Returns the slots to announce (possibly none). Mutates the per-process
    memory: a slot that fires is remembered under its tray identity; a slot
    that climbed back above threshold + hysteresis, whose spool changed, that
    is no longer loaded or bound, or that BamDude's own inventory tracking
    owns, is forgotten.
    """
    threshold = await read_threshold(db)
    loaded = build_loaded_filaments(status, printer_id) if status is not None else []
    loaded_ids = {f["global_tray_id"] for f in loaded}
    for key in [k for k in _announced if k[0] == printer_id and k[1] not in loaded_ids]:
        del _announced[key]
    if threshold <= 0 or not loaded:
        return []

    spoolman, grams, labels = await _bindings(db, printer_id, loaded)
    to_announce: list[LowSlot] = []
    for f in loaded:
        gtid = f["global_tray_id"]
        key = (printer_id, gtid)
        if gtid not in grams or not spoolman:
            # Unbound: unknown, not empty — the printer's counter is not asked.
            # BamDude-bound: usage tracking warns for this spool with a
            # persisted memory. Neither gets a second announcer.
            _announced.pop(key, None)
            continue
        percent = _percent(grams[gtid], labels.get(gtid))
        if percent is None:
            continue
        identity = _identity(f)
        if percent < threshold:
            if _announced.get(key) == identity:
                continue
            _announced[key] = identity
            to_announce.append(LowSlot(gtid, _slot_label(gtid), percent, f.get("color") or None))
        elif key in _announced and (percent >= threshold + HYSTERESIS or _announced[key] != identity):
            del _announced[key]
    return to_announce


def _memory_of(printer_id: int) -> dict[str, str]:
    return {str(gtid): identity for (pid, gtid), identity in _announced.items() if pid == printer_id}


async def _load(db: AsyncSession | None, printer_id: int, life: int) -> None:
    """Read the printer's stored memory into ``_announced``, once per printer and process."""
    from backend.app.models.printer import Printer
    from backend.app.services.printer_manager import printer_manager

    if printer_id in _stored or db is None:
        return
    try:
        stored = await db.scalar(select(Printer.filament_low_announced).where(Printer.id == printer_id))
    except Exception as e:  # noqa: BLE001 — without the memory the slot announces, as before m298
        logger.warning("Could not read the low-filament memory of printer %s: %s", printer_id, e)
        return
    if not printer_manager.life_holds(printer_id, life):
        return
    memory: dict[str, str] = {}
    for gtid, identity in (stored if isinstance(stored, dict) else {}).items():
        try:
            key = (printer_id, int(gtid))
        except (TypeError, ValueError):
            continue
        memory[str(key[1])] = str(identity)
        _announced.setdefault(key, str(identity))
    _stored[printer_id] = memory


async def _store(printer_id: int, life: int) -> None:
    """Write the printer's memory to its record when it changed; a failure is retried at the next check."""
    from backend.app.core.database import async_session
    from backend.app.models.printer import Printer
    from backend.app.services.printer_manager import printer_manager

    if printer_id not in _stored:
        return  # never read: writing now would drop what the record holds
    memory = _memory_of(printer_id)
    if memory == _stored[printer_id]:
        return
    try:
        async with async_session() as db:
            if not await printer_manager.hold_record(db, printer_id, life=life):
                return
            await db.execute(
                update(Printer)
                .where(Printer.id == printer_id)
                .values(filament_low_announced=memory or None, updated_at=Printer.updated_at)
            )
            await db.commit()
        _stored[printer_id] = memory
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not store the low-filament memory of printer %s: %s", printer_id, e)


async def check_printer(db: AsyncSession, printer_id: int) -> int:
    """Evaluate one printer off its live status and send what crossed. Returns
    how many events were sent. Best-effort: never raises into the AMS sync."""
    from backend.app.services.notification_service import notification_service
    from backend.app.services.printer_manager import printer_manager

    try:
        life = printer_manager.printer_life(printer_id)
        status = printer_manager.get_status(printer_id)
        printer = printer_manager.get_printer(printer_id)
        await _load(db, printer_id, life)
        low = await evaluate(db, printer_id, status)
        await _store(printer_id, life)
        if not low:
            return 0
        printer_name = getattr(printer, "name", None) or f"Printer {printer_id}"
        for slot in low:
            from backend.app.services.mqtt_relay import mqtt_relay

            await mqtt_relay.on_filament_low(printer_id, slot.label, slot.percent, color=slot.color)
            await notification_service.on_filament_low(
                printer_id, printer_name, slot.label, slot.percent, db, color=slot.color
            )
        return len(low)
    except Exception as e:  # noqa: BLE001 — a notification must never break the AMS sync
        logger.warning("filament_low check failed for printer %s: %s", printer_id, e)
        return 0


def forget_printer(printer_id: int) -> None:
    """Drop the memory for a printer (tests, and a printer that was removed)."""
    for key in [k for k in _announced if k[0] == printer_id]:
        del _announced[key]
    _stored.pop(printer_id, None)
