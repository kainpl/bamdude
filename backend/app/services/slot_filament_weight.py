"""A slot's remaining weight on the printer, from the inventory — the one sender (G03 §W, upstream #3586).

Bambu Studio sets it from a slot's material dialog on the models whose printer profile declares
``support_filament_remain_edit`` (the H3C and P3C): a total and a remaining weight in grams
(``set_filament_weight``), which the printer then reports as the tray's ``remain`` percentage. BamDude
sends its assigned spool's figures the same way, from the built-in inventory or from Spoolman, so the
printer follows the inventory instead of a tray at ``remain: -1``.

Everything that sends the weight goes through :func:`send_weights`; four things ask for it
(``test_slot_weight_has_one_sender.py`` names each caller):

1. a slot's filament setting accepted by the printer (``bambu_mqtt`` sends ``ams_filament_setting``
   with ``weight_follows``, and the answer calls :func:`setting_accepted`) — at once when the slot
   already held that preset, as Studio;
2. a tag door that sends no setting (``spool_tag_matcher.auto_assign_spool``): :func:`mark_pending`,
   and the route's :func:`request_pass` after its commit; and a tag read ``tag_preset`` decides on (a
   reload, Re-read RFID, a power cycle — the tray shows the tag's own weight again): it marks the slot,
   and the AMS push's own pass sends it;
3. an AMS push (``main.on_ams_change``): a slot seen empty that filled again, a tray reporting
   ``remain`` -1;
4. a print's booking (:func:`print_booked`): the live end once its completion block is over, the
   reconcile after its commit. The new remaining weight goes to every tray whose percentage no longer
   reads as the inventory's.

Holds: no weight while the printer has a print not booked yet (``usage_tracker.print_is_unbooked``) —
the slot stays pending and the booking's pass sends it; none while a restore wants a restart, none for
a printer whose record changed life — each asked again right before the publish, after the reads; a
Spoolman that does not answer is asked again by this service's own task, and the passes it replays
(each with its own ``refresh``) are this service's tasks too (lifespan :func:`stop` cancels them). No
database transaction stays open while Spoolman is asked. A tray with an RFID tag gets a weight only when the tag is the
assigned spool's. Each fill gets each weight once, so a printer that refuses is not asked on every
push. After a restart nothing is remembered, so the first pass sends only to a tray at ``remain`` -1
or one whose percentage does not read as the inventory's — never to every tray.

The remain% weight sync (``main.on_ams_change``, both Sync buttons, Spoolman's) asks
:func:`remain_is_a_reading` on these models: a tray without the assigned spool's tag shows our own
figure, so it is never read back (our rule «assigned inventory is the filament truth» — upstream
follows it once it shows what was sent); a tagged one only once it shows what was sent, and never when
the inventory's figure already reads as its percentage.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from backend.app.utils.tag_normalization import is_bambu_tray_uuid

logger = logging.getLogger(__name__)

# Bambu Studio's limits (DevFilamentWeight.h): both weights 1-10000 g, the remaining weight no more than
# the total, and at most 1000 g remaining for a Bambu Lab RFID spool.
MIN_GRAMS = 1
MAX_GRAMS = 10000
MAX_RFID_REMAIN_GRAMS = 1000


class FilamentWeight(NamedTuple):
    """What ``set_filament_weight`` sends for a slot, in grams."""

    total: int
    remain: int
    rfid: bool = False

    @property
    def percent(self) -> int:
        """The ``remain`` the printer reports for this weight; the firmware truncates it."""
        return self.remain * 100 // self.total

    def is_valid(self) -> bool:
        cap = MAX_RFID_REMAIN_GRAMS if self.rfid else MAX_GRAMS
        return MIN_GRAMS <= self.remain <= min(self.total, cap) and MIN_GRAMS <= self.total <= MAX_GRAMS


def _grams(value: object) -> int | None:
    # A bool is an int in Python; True must not read as 1 g.
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return round(value)


def filament_weight(total: object, remain: object, *, rfid: bool = False) -> FilamentWeight | None:
    """The weight to send for a spool of ``total`` g net with ``remain`` g left, or None.

    None when either is missing, the total is outside Studio's limits, or less than a gram is left.
    A remaining weight above the total counts as a full spool; a Bambu Lab RFID spool's is capped at
    1000 g, as in Studio.
    """
    total_g, remain_g = _grams(total), _grams(remain)
    if total_g is None or remain_g is None or not MIN_GRAMS <= total_g <= MAX_GRAMS:
        return None
    remain_g = min(remain_g, total_g, MAX_RFID_REMAIN_GRAMS if rfid else MAX_GRAMS)
    if remain_g < MIN_GRAMS:
        return None
    return FilamentWeight(total_g, remain_g, rfid)


def inventory_weight(label_weight: object, weight_used: object, *, rfid: bool = False) -> FilamentWeight | None:
    """The weight to send for a built-in inventory spool: its label weight, less what it has used."""
    if isinstance(label_weight, bool) or not isinstance(label_weight, int | float) or label_weight <= 0:
        return None
    used = weight_used if isinstance(weight_used, int | float) and not isinstance(weight_used, bool) else 0
    return filament_weight(label_weight, label_weight - used, rfid=rfid)


def reads_as(total: object, remaining: object, remain_pct: int, *, rfid: bool = False) -> bool:
    """Whether a spool of ``total`` g with ``remaining`` g left already shows as ``remain_pct``.

    The printer reports a slot's weight as a percentage it rounds down: 965 g of a 1000 g spool, sent
    as the slot's weight, comes back as 96 %. A figure that comes to the printer's percentage, as it
    stands or as it is sent (whole grams, at most 1000 g for a Bambu Lab spool), is the precise one;
    replacing it with the percentage's grams would only lose the difference.
    """
    if (
        not isinstance(total, int | float)
        or not isinstance(remaining, int | float)
        or isinstance(total, bool)
        or isinstance(remaining, bool)
        or not math.isfinite(total)
        or not math.isfinite(remaining)
    ):
        return False
    if total > 0 and 0 <= remaining <= total and int(remaining * 100 // total) == remain_pct:
        return True
    sent = filament_weight(total, remaining, rfid=rfid)
    return sent is not None and sent.percent == remain_pct


def is_rfid_tray(tray: Mapping[str, Any] | None) -> bool:
    """True when the AMS read a Bambu Lab RFID tag in this tray."""
    return isinstance(tray, Mapping) and is_bambu_tray_uuid(tray.get("tray_uuid"))


def _tag(value: object) -> str:
    """A tag as the inventories store it: no quotes (Spoolman's extra.tag is JSON), uppercase."""
    return value.strip().strip('"').upper() if isinstance(value, str) else ""


def tray_tags(tray: Mapping[str, Any] | None) -> set[str]:
    """The RFID identifiers the AMS reports for a tray, in every form an inventory may hold them."""
    if not isinstance(tray, Mapping):
        return set()
    tags = {tag for tag in (_tag(tray.get("tray_uuid")), _tag(tray.get("tag_uid"))) if tag.strip("0")}
    uid = _tag(tray.get("tag_uid"))
    # The AMS reports a Bambu chip's 4-byte UID padded to 8 bytes ("D3E68F32" as "D3E68F3200000100");
    # a native tag holds the chip's own 4.
    if len(uid) == 16 and uid[:8].strip("0"):
        tags.add(uid[:8])
    return tags


def spoolman_spool_tags(spool: Mapping[str, Any]) -> set[str]:
    """The tags a Spoolman spool carries: its native tags (Spoolman 0.27+) and extra.tag."""
    tags = {_tag(t.get("uid")) for t in spool.get("tags") or [] if isinstance(t, Mapping)}
    extra = spool.get("extra")
    if isinstance(extra, Mapping):
        tags.add(_tag(extra.get("tag")))
    return tags - {""}


def inventory_spool_tags(spool) -> set[str]:
    """The tags a built-in inventory spool carries (``tag_uid``, ``tray_uuid``)."""
    return {tag for tag in (_tag(getattr(spool, "tag_uid", None)), _tag(getattr(spool, "tray_uuid", None))) if tag} - {
        ""
    }


def tray_remain(tray: Mapping[str, Any] | None) -> int | None:
    """The tray's ``remain`` percentage as the printer reports it (-1: no weight), or None."""
    if not isinstance(tray, Mapping):
        return None
    try:
        return int(tray.get("remain"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def model_takes_weight(model: str | None, *, rfid: bool = False) -> bool:
    """Studio's capability: ``support_filament_remain_edit``, and ``..._rfid`` too for an RFID tray."""
    from backend.app.utils.printer_configs import get_device_support_flags

    flags = get_device_support_flags(model)
    if not flags.get("support_filament_remain_edit"):
        return False
    return not rfid or bool(flags.get("support_filament_remain_edit_rfid"))


def slot_takes_weight(model: str | None, ams_id: int, weight: FilamentWeight) -> bool:
    """Whether a printer of ``model`` takes ``weight`` for a slot of unit ``ams_id``.

    Not for an external input (stored ``(255, n)``): its addressing for this command has not been
    captured from a printer.
    """
    return ams_id != 255 and weight.is_valid() and model_takes_weight(model, rfid=weight.rfid)


# ── which fill has had which weight ──────────────────────────────────────────

Slot = tuple[int, int, int]  # (printer_id, ams_id, tray_id)
INVENTORY = "inventory"
SPOOLMAN = "spoolman"
SpoolKey = tuple[str, int]  # (INVENTORY or SPOOLMAN, the spool's id there)

# How long a weight sent to a slot may take to show in its tray: the setting's answer it may wait for
# (10 s, bambu_mqtt) and the push after it. Transient on purpose (r4 I4).
SHOW_SECONDS = 30.0
# While Spoolman does not answer, it is asked again after these many seconds; the last one repeats.
RETRY_DELAYS = (30.0, 60.0, 120.0, 300.0)

# Slots whose next fill gets its spool's weight: seen empty, given a spool, or a setting accepted.
_pending: set[Slot] = set()
# The spool and the weight each slot's current fill was given (None: it had none to give).
_handled: dict[Slot, tuple[SpoolKey, FilamentWeight | None]] = {}
# Slots sent a weight their tray has not shown yet: the spool, the percent it comes to, until when.
_showing: dict[Slot, tuple[SpoolKey, int, float]] = {}
# Printers whose first pass since this process started has run (the restart rule).
_seen: set[int] = set()
# Printers whose pass waits for Spoolman to answer, and whether that pass was a refresh (the booking's).
_waiting_for_spoolman: dict[int, bool] = {}
_spoolman_down = False
_retry_task: asyncio.Task | None = None
_tasks: set[asyncio.Task] = set()
_open = False

# Indirection so tests can move the clock without touching time.monotonic.
_now = time.monotonic


def _printer_takes_weight(printer_id: int) -> bool:
    """Whether the printer's model takes a slot weight at all (its live client's model, else the cached one)."""
    from backend.app.services.printer_manager import printer_manager

    client = printer_manager.get_client(printer_id)
    model = getattr(client, "model", None) if client is not None else None
    return model_takes_weight(model if model is not None else printer_manager.get_model(printer_id))


def mark_pending(slot: Slot) -> None:
    """The slot was seen empty, given a spool, or had its setting accepted: its fill needs the weight.

    Only on a printer whose model takes a weight: a mark nothing would ever send and clear would
    keep the tray out of its start snapshots for good (W5)."""
    if not _printer_takes_weight(slot[0]):
        return
    _handled.pop(slot, None)
    _showing.pop(slot, None)
    _pending.add(slot)


def _note(slot: Slot, spool: SpoolKey, weight: FilamentWeight | None, *, sent: bool) -> None:
    _handled[slot] = (spool, weight)
    _pending.discard(slot)
    if sent and weight is not None:
        _showing[slot] = (spool, weight.percent, _now() + SHOW_SECONDS)
    else:
        _showing.pop(slot, None)


def _in_flight(slot: Slot, spool: SpoolKey, tray: Mapping[str, Any]) -> bool:
    showing = _showing.get(slot)
    if showing is None:
        return False
    shown_for, percent, until = showing
    if shown_for == spool and tray_remain(tray) != percent and _now() < until:
        return True
    _showing.pop(slot, None)
    return False


def _due(slot: Slot, spool: SpoolKey, tray: Mapping[str, Any], *, refresh: bool) -> bool:
    """Before any weight is read: whether this slot may need one now."""
    if _in_flight(slot, spool, tray):
        return False
    if slot in _pending or refresh:
        return True
    remain = tray_remain(tray)
    handled = _handled.get(slot)
    return remain is not None and remain < 0 and (handled is None or handled[0] != spool)


def _fresh(slot: Slot, spool: SpoolKey, tray: Mapping[str, Any], weight: FilamentWeight) -> bool:
    """With the weight in hand: whether it goes out (once per fill and weight)."""
    if _handled.get(slot) == (spool, weight):
        return False
    remain = tray_remain(tray)
    if slot in _pending or remain is None or remain < 0:
        return True
    return not reads_as(weight.total, weight.remain, remain, rfid=weight.rfid)


def reads_spool(slot: Slot, spool: SpoolKey, tray: Mapping[str, Any]) -> bool:
    """Whether the tray's ``remain`` may be a reading of ``spool``: not while its weight is due, nor
    while a weight sent to it has not shown yet (up to SHOW_SECONDS)."""
    if slot in _pending:
        return False
    remain = tray_remain(tray)
    if remain is None or remain < 0:
        return False
    return not _in_flight(slot, spool, tray)


def remain_is_a_reading(
    model: str | None,
    slot: Slot,
    spool: SpoolKey,
    tray: Mapping[str, Any],
    *,
    spool_tags: set[str],
    total: object,
    remaining: object,
) -> bool:
    """Whether a remain% weight sync may write the inventory from this tray (G03 §W7).

    Every model without ``support_filament_remain_edit``: yes, as before. On those that take our
    weight: a tray without the assigned spool's tag shows our own figure — never read back, up or
    down; a tagged one only once it shows what was sent, and not when the inventory's figure already
    reads as its percentage (a phantom charge of up to 1 % on every echo).
    """
    if not model_takes_weight(model):
        return True
    if not (tray_tags(tray) & spool_tags):
        return False
    if not reads_spool(slot, spool, tray):
        return False
    remain = tray_remain(tray)
    return remain is None or not reads_as(total, remaining, remain, rfid=is_rfid_tray(tray))


def weight_pending(printer_id: int, ams_id: int, tray_id: int, tray: Mapping[str, Any] | None = None) -> bool:
    """A slot whose weight is still to go or has not shown yet: its ``remain`` is no start figure
    (W5 — the start snapshots of path 2 and of Spoolman's no-3MF report leave it out)."""
    slot = (printer_id, ams_id, tray_id)
    if slot in _pending:
        return True
    showing = _showing.get(slot)
    if showing is None:
        return False
    _spool, percent, until = showing
    return _now() < until and (tray is None or tray_remain(tray) != percent)


# ── the pass ─────────────────────────────────────────────────────────────────


class _SpoolmanDown(Exception):
    """Spoolman did not answer; the pass waits for it (the retry task)."""


def _live_trays(state) -> tuple[dict[tuple[int, int], dict], set[tuple[int, int]]]:
    """``(filled trays by (ams, tray), empty slots)`` of the printer's live AMS state; no externals."""
    from backend.app.services.ams_slot_presence import spool_present

    raw = getattr(state, "raw_data", None)
    raw = raw if isinstance(raw, dict) else {}
    units = raw.get("ams")
    if isinstance(units, dict):
        units = units.get("ams", [])
    filled: dict[tuple[int, int], dict] = {}
    empty: set[tuple[int, int]] = set()
    for unit in units if isinstance(units, list) else []:
        if not isinstance(unit, dict):
            continue
        try:
            ams_id = int(unit.get("id", 0))
        except (TypeError, ValueError):
            continue
        for tray in unit.get("tray", []) or []:
            if not isinstance(tray, dict):
                continue
            try:
                tray_id = int(tray.get("id", 0))
            except (TypeError, ValueError):
                continue
            if spool_present(tray) is False:
                empty.add((ams_id, tray_id))
            # Only a slot with a filament set: like Bambu Studio, the weight follows a filament setting.
            elif (tray.get("tray_type") or "").strip():
                filled[(ams_id, tray_id)] = tray
    return filled, empty


async def _spoolman_client(db):
    from backend.app.api.routes.settings import get_setting
    from backend.app.services.spoolman import get_spoolman_client, init_spoolman_client

    client = await get_spoolman_client()
    if client is not None:
        return client
    url = await get_setting(db, "spoolman_url")
    return await init_spoolman_client(url) if url else None


async def _spoolman_on(db) -> bool:
    from backend.app.api.routes.settings import get_setting

    return (await get_setting(db, "spoolman_enabled") or "").strip().lower() == "true"


async def _inventory_weights(db, printer_id: int, trays: dict[tuple[int, int], dict], refresh: bool):
    """``[(slot, spool key, weight or None, why)]`` of the built-in inventory's due slots."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from backend.app.models.spool_assignment import SpoolAssignment

    rows = (
        (
            await db.execute(
                select(SpoolAssignment)
                .where(SpoolAssignment.printer_id == printer_id)
                .options(selectinload(SpoolAssignment.spool))
            )
        )
        .scalars()
        .all()
    )
    out = []
    for row in rows:
        tray = trays.get((row.ams_id, row.tray_id))
        slot = (printer_id, row.ams_id, row.tray_id)
        key = (INVENTORY, row.spool_id)
        if tray is None or row.spool is None or not _due(slot, key, tray, refresh=refresh):
            continue
        tags = tray_tags(tray)
        if tags and not tags & inventory_spool_tags(row.spool):
            out.append((slot, key, None, "the tag in the tray is not this spool's"))
            continue
        weight = inventory_weight(row.spool.label_weight, row.spool.weight_used, rfid=is_rfid_tray(tray))
        out.append((slot, key, weight, "" if weight is not None else "no weight within Studio's limits"))
    return out


class _SpoolmanSlot(NamedTuple):
    ams_id: int
    tray_id: int
    number: int
    registered: str | None


async def _spoolman_due(db, printer_id: int, trays: dict[tuple[int, int], dict], refresh: bool):
    """The Spoolman bindings of the due slots, as plain values, and the client to ask — read in the
    session, so the transaction ends before Spoolman is asked (W6)."""
    from sqlalchemy import select

    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment

    rows = (
        (await db.execute(select(SpoolmanSlotAssignment).where(SpoolmanSlotAssignment.printer_id == printer_id)))
        .scalars()
        .all()
    )
    due = [
        _SpoolmanSlot(row.ams_id, row.tray_id, row.spoolman_spool_id, row.spool_registered)
        for row in rows
        if (row.ams_id, row.tray_id) in trays
        and _due(
            (printer_id, row.ams_id, row.tray_id),
            (SPOOLMAN, row.spoolman_spool_id),
            trays[(row.ams_id, row.tray_id)],
            refresh=refresh,
        )
    ]
    return due, (await _spoolman_client(db) if due else None)


async def _spoolman_weights(client, printer_id: int, trays: dict[tuple[int, int], dict], due: list[_SpoolmanSlot]):
    """``[(slot, spool key, weight or None, why)]`` of Spoolman's due slots; raises ``_SpoolmanDown``."""
    from backend.app.services import spoolman_spool_identity as identity
    from backend.app.services.spoolman import SpoolmanNotFoundError, SpoolmanUnavailableError
    from backend.app.services.spoolman_weights import spool_net_weight

    if client is None:
        return []
    out = []
    for row in due:
        slot = (printer_id, row.ams_id, row.tray_id)
        key = (SPOOLMAN, row.number)
        tray = trays[(row.ams_id, row.tray_id)]
        try:
            spool = await client.get_spool(row.number)
        except SpoolmanUnavailableError as exc:
            raise _SpoolmanDown(str(exc)) from exc
        except SpoolmanNotFoundError:
            spool = None
        except Exception as exc:  # noqa: BLE001 - not noted: the next pass asks again
            logger.warning("Could not read Spoolman spool %s for its slot weight: %s", row.number, exc)
            continue
        # The binding is confirmed first (m266): a number that names another spool now writes nothing,
        # and one with no stamp yet is adopted, as every writer from a binding does.
        judged = identity.verdict(row.registered, spool)
        if judged in (identity.GONE, identity.OTHER):
            out.append((slot, key, None, "the binding does not name this spool in Spoolman"))
            continue
        if judged == identity.UNKNOWN:
            await identity.adopt_now(row.number, identity.stamp_of(spool))
        tags = tray_tags(tray)
        if tags and not tags & spoolman_spool_tags(spool):
            out.append((slot, key, None, "the tag in the tray is not this spool's"))
            continue
        weight = filament_weight(spool_net_weight(spool), spool.get("remaining_weight"), rfid=is_rfid_tray(tray))
        out.append((slot, key, weight, "" if weight is not None else "no weight within Studio's limits"))
    return out


async def send_weights(
    printer_id: int, *, refresh: bool = False, only: Iterable[tuple[int, int]] | None = None
) -> None:
    """The one sender: give the printer's due slots their assigned spools' weights (G03 §W).

    ``refresh`` sends to every assigned tray whose percentage does not read as the inventory's (the
    booking's new remaining weight); otherwise only to the slots pending a weight and the trays at
    ``remain`` -1. ``only`` limits the pass to those slots. Never raises.
    """
    try:
        await _send_weights(printer_id, refresh=refresh, only=set(only) if only is not None else None)
    except Exception:  # noqa: BLE001 - a weight is a courtesy to the printer, never a fault of the caller
        logger.warning("Slot weight pass failed for printer %s", printer_id, exc_info=True)


async def _send_weights(printer_id: int, *, refresh: bool, only: set[tuple[int, int]] | None) -> None:
    from backend.app.core.database import async_session
    from backend.app.services.farm_startup_guard import farm_startup_guard
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.usage_tracker import print_is_unbooked

    client = printer_manager.get_client(printer_id)
    model = getattr(client, "model", None) if client is not None else None
    if client is None or not model_takes_weight(model):
        return
    if farm_startup_guard.restart_required:
        return  # a restore wants a restart: nothing goes to a printer until then
    life = printer_manager.printer_life(printer_id)
    state = printer_manager.get_status(printer_id)
    if state is None or not getattr(state, "connected", False):
        return  # a disconnected printer's state is its last report; its next push runs the pass
    filled, empty = _live_trays(state)
    for ams_id, tray_id in empty:
        mark_pending((printer_id, ams_id, tray_id))
    if printer_id not in _seen:
        _seen.add(printer_id)
        refresh = True  # the restart rule: nothing is remembered from before this process
    if only is not None:
        filled = {key: tray for key, tray in filled.items() if key in only}
    if not filled:
        return
    if not refresh and not any(
        (printer_id, *key) in _pending or (tray_remain(tray) or 0) < 0 for key, tray in filled.items()
    ):
        return  # nothing pending and no tray without a weight: no read at all (most pushes)
    if print_is_unbooked(printer_id, state):
        return  # the slots stay pending: the booking's pass sends them
    awaiting = getattr(client, "setting_awaits_answer", None)
    if callable(awaiting):
        # A setting the weight follows has not been answered yet: the answer runs the pass.
        filled = {key: tray for key, tray in filled.items() if not awaiting(*key)}

    spoolman_due: list[_SpoolmanSlot] = []
    async with async_session() as db:
        spoolman = await _spoolman_on(db)
        if spoolman:
            spoolman_due, spoolman_client = await _spoolman_due(db, printer_id, filled, refresh)
        else:
            weights = await _inventory_weights(db, printer_id, filled, refresh)
            label = "Spool"
    if spoolman:
        try:
            weights = await _spoolman_weights(spoolman_client, printer_id, filled, spoolman_due)
        except _SpoolmanDown as exc:
            if _spoolman_failed(printer_id, refresh=refresh):
                logger.warning("Spoolman is unreachable, slot weights wait until it answers: %s", exc)
            return
        if _spoolman_answered(printer_id):
            logger.info("Spoolman answers again, sending the slot weights that waited")
        label = "Spoolman spool"

    for slot, key, weight, why in weights:
        _printer, ams_id, tray_id = slot
        tray = filled[(ams_id, tray_id)]
        if weight is None:
            if _handled.get(slot) != (key, None):
                logger.info(
                    "%s %d in printer %d AMS%d-T%d: not sending its weight, %s",
                    label,
                    key[1],
                    printer_id,
                    ams_id,
                    tray_id,
                    why,
                )
            _note(slot, key, None, sent=False)
            continue
        if not _fresh(slot, key, tray, weight):
            if slot in _pending:
                _note(slot, key, weight, sent=False)
            continue
        # Asked again after the reads, with no await before the publish: a print that started, a
        # restore that began, or a record that changed life while the weights were read sends nothing.
        if not printer_manager.printer_life_is_current(printer_id, life):
            return  # the printer's record changed life while the weights were read
        if farm_startup_guard.restart_required or print_is_unbooked(printer_id, printer_manager.get_status(printer_id)):
            return  # the slots stay as they are: the booking's pass (or the restart) sends them
        logger.info(
            "%s %d in printer %d AMS%d-T%d: sending its weight, %d of %d g",
            label,
            key[1],
            printer_id,
            ams_id,
            tray_id,
            weight.remain,
            weight.total,
        )
        if not client.ams_set_filament_weight(ams_id, tray_id, weight):
            if not getattr(getattr(client, "state", None), "connected", False):
                return  # not noted: tried again once the printer is back
            _note(slot, key, weight, sent=False)
            continue
        _note(slot, key, weight, sent=True)


# ── the four inputs ──────────────────────────────────────────────────────────


async def setting_accepted(printer_id: int, ams_id: int, tray_id: int) -> None:
    """Input 1: the printer accepted a slot's filament setting the weight follows (or the slot held it)."""
    mark_pending((printer_id, ams_id, tray_id))
    await send_weights(printer_id, only=[(ams_id, tray_id)])


async def ams_changed(printer_id: int) -> None:
    """Input 3: an AMS push — a slot seen empty that filled, a tray reporting ``remain`` -1."""
    await send_weights(printer_id)


async def print_booked(printer_id: int) -> None:
    """Input 4: a print on the printer is booked (the live end, the reconcile): its new remaining weights."""
    await send_weights(printer_id, refresh=True)


def request_pass(printer_id: int) -> None:
    """Input 2's tail: a door that gave a slot its spool and committed asks for the pass (a task this
    service owns; :func:`stop` cancels it)."""
    _spawn(send_weights(printer_id))


def _spawn(coro) -> None:
    if not _open:
        coro.close()
        return
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# ── Spoolman outages ─────────────────────────────────────────────────────────


def _spoolman_failed(printer_id: int, *, refresh: bool) -> bool:
    """Spoolman could not be read for a printer's weights. True the first time, until it answers.

    The printer waits with its pass's ``refresh``: a booking's refresh that waited is replayed as one."""
    global _spoolman_down
    first, _spoolman_down = not _spoolman_down, True
    _waiting_for_spoolman[printer_id] = _waiting_for_spoolman.get(printer_id, False) or refresh
    _schedule_retry()
    return first


def _spoolman_answered(printer_id: int) -> bool:
    global _spoolman_down
    was_down, _spoolman_down = _spoolman_down, False
    _waiting_for_spoolman.pop(printer_id, None)
    return was_down


def _schedule_retry() -> None:
    global _retry_task
    if not _open or (_retry_task is not None and not _retry_task.done()):
        return
    try:
        _retry_task = asyncio.get_running_loop().create_task(_retry_when_spoolman_answers())
    except RuntimeError:
        return


async def _spoolman_answers() -> bool:
    from backend.app.core.database import async_session

    async with async_session() as db:
        if not await _spoolman_on(db):
            return True  # nothing waits for Spoolman once it is no longer the inventory
        client = await _spoolman_client(db)
    return client is None or bool(await client.health_check())


async def _retry_when_spoolman_answers() -> None:
    """Ask Spoolman until it answers, then run the pass for every printer that waited."""
    global _retry_task
    attempt = 0
    while _waiting_for_spoolman:
        await asyncio.sleep(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
        attempt += 1
        try:
            if await _spoolman_answers():
                break
        except Exception:  # noqa: BLE001 - asked again after the next delay
            logger.debug("Spoolman probe for the slot weights failed", exc_info=True)
    _retry_task = None  # dropped first: a pass that finds Spoolman gone again schedules the next one
    waiting = sorted(_waiting_for_spoolman.items())
    _waiting_for_spoolman.clear()
    for printer_id, refresh in waiting:
        _spawn(send_weights(printer_id, refresh=refresh))  # owned: stop() cancels them


# ── lifespan ─────────────────────────────────────────────────────────────────


def start() -> None:
    """Lifespan: the service may own tasks from now on."""
    global _open
    _open = True


async def stop() -> None:
    """Lifespan shutdown: cancel the retry task and the passes this service owns, and forget everything."""
    global _open, _retry_task
    _open = False
    tasks = [task for task in (_retry_task, *_tasks) if task is not None and not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    reset()


def reset() -> None:
    """Forget every slot, any Spoolman outage and the passes waiting for it (shutdown, tests)."""
    global _spoolman_down, _retry_task
    _retry_task = None
    _tasks.clear()
    _pending.clear()
    _handled.clear()
    _showing.clear()
    _seen.clear()
    _waiting_for_spoolman.clear()
    _spoolman_down = False
