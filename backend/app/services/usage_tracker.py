"""Automatic filament consumption tracking.

Captures AMS tray remain% at print start, then computes consumption
deltas at print complete to update spool weight_used and last_used.

Primary tracking uses 3MF slicer estimates (precise per-filament data).
AMS remain% delta is the fallback for trays not covered by 3MF data.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_usage_history import AMS_SYNC_STATUS, RUNOUT_STATUS, SpoolUsageHistory
from backend.app.services.print_usage_journal import without_stale_refill_runouts
from backend.app.utils.filament_remaining import usable_remain_percent
from backend.app.utils.tray_ids import (
    TrayLayout,
    ams_ht_from_flat_mapping,
    decode_wire_slot,
    global_tray_id,
    names_loaded_source,
    slot_key,
    state_is_direct_rack,
    unit_type,
)
from backend.app.utils.tray_split import CompletionSnapshot, printed_bound, sole_owner, split_weight

logger = logging.getLogger(__name__)


def _printer_layout(manager, printer_id: int | None) -> TrayLayout:
    """The printer's tray numbering (``utils/tray_ids``), live or from its model; none known otherwise.

    ``manager`` is the caller's printer manager (the global one when None).
    Anything that is not a ``TrayLayout`` (a stand-in manager) is no layout:
    every other printer reads the same without one.
    """
    from backend.app.services.printer_manager import tray_layout_of

    return tray_layout_of(printer_id, manager)


def _decode_mqtt_mapping(mapping_raw: list | None, layout: TrayLayout | None = None) -> list[int] | None:
    """Decode MQTT mapping field (snow-encoded) to bamdude global tray IDs.

    The printer's MQTT mapping field is an array indexed by slicer filament slot
    (0-based). Each value uses snow encoding: ams_hw_id * 256 + local_slot.
    65535 means unmapped.

    Returns a list of bamdude global tray IDs (or -1 for unmapped), or None if
    no valid mappings found.
    """
    if not isinstance(mapping_raw, list) or not mapping_raw:
        return None

    result = []
    for value in mapping_raw:
        # Regular AMS (sequential global ID), AMS-HT (its unit id), a rack AMS
        # (by its type), the external input (254 / 255; a direct rack's own id);
        # anything else unmapped — ``utils/tray_ids.decode_wire_slot``.
        decoded = decode_wire_slot(value, layout) if isinstance(value, int) else None
        result.append(-1 if decoded is None else decoded)

    # Only return if at least one valid mapping exists
    if all(v < 0 for v in result):
        return None

    return result


def _spool_color_to_hex(rgba: str | None) -> str | None:
    """Normalise a ``Spool.rgba`` value (``RRGGBBAA`` hex, no ``#``) to the
    ``#RRGGBB`` form archives store in ``filament_color``.

    Alpha is dropped — the archive colour list and the Color Distribution
    graph treat filament colour as opaque. Returns ``None`` for a missing or
    too-short value so the caller can fall back to the 3MF colour.
    """
    if not rgba:
        return None
    h = rgba.strip().lstrip("#")
    if len(h) < 6:
        return None
    return "#" + h[:6].upper()


def _archive_colors_from_spools(filament_usage: list[dict], results: list[dict]) -> list[str] | None:
    """Slot-ordered, de-duplicated hex colours for an archive's ``filament_color``.

    Per slot, the resolved inventory-spool colour wins; a slot with no matched
    spool (or a spool that carries no colour) falls back to that slot's own 3MF
    ``filament_colour``. Both are normalised to ``#RRGGBB`` (alpha dropped) via
    :func:`_spool_color_to_hex`, so the archive-row colour circles and the Color
    Distribution graph stay renderable and consistent.

    The slicer's 3MF carries its own ``filament_colour`` per slot — picked
    independently of the colour the user curates on the matched inventory spool.
    So an archive printed from a ``#000000`` inventory spool would otherwise show
    the slicer's near-black ``#161616``; the curated spool colour is authoritative.

    Replaces the earlier all-or-nothing behaviour: a partial match no longer
    drops the unmatched slots' colours — they keep their 3MF colour — so a print
    that mixes loaded-spool and sliced colours is represented faithfully (#1494
    follow-up). Returns ``None`` only when no used slot yields any colour.
    """
    used: list[tuple[int, str | None]] = [
        (u["slot_id"], u.get("color"))
        for u in filament_usage
        if u.get("used_g", 0) > 0 and u.get("slot_id") is not None
    ]
    if not used:
        return None

    spool_color: dict[int, str] = {}
    for r in results:
        slot_id = r.get("slot_id")
        color = r.get("color")
        if slot_id is not None and color:
            spool_color.setdefault(slot_id, color)

    ordered: list[str] = []
    for slot_id, mf_color in sorted(used, key=lambda x: x[0]):
        color = spool_color.get(slot_id) or _spool_color_to_hex(mf_color)
        if color and color not in ordered:
            ordered.append(color)
    return ordered or None


def _archive_types_from_spools(filament_usage: list[dict], results: list[dict]) -> list[str] | None:
    """Slot-ordered, de-duplicated materials for an archive's ``filament_type``.

    Per slot the resolved inventory-spool material wins; a slot with no matched
    spool (or a spool carrying no material) falls back to that slot's own 3MF
    ``type``. Exact mirror of :func:`_archive_colors_from_spools` — both fields are
    stamped from the same ``slice_info`` at archive creation and must be refined
    the same way.

    The 3MF records the type it was *sliced for*. When a slot is hand-mapped in the
    Print dialog to a differently-typed loaded spool — a PLA slice routed to the
    only loaded PETG slot — that sliced type misfiles the run in the archive card,
    the material filter and the Statistics material graphs, even though the
    deduction correctly hit the PETG spool.

    Diverges from upstream's all-or-nothing gate for the same reason the colour
    helper does: a partial match keeps the unmatched slots' sliced type instead of
    discarding every resolved material. Returns ``None`` only when no used slot
    yields any material at all.

    ``material`` is ``isinstance``-checked because the Spoolman caller feeds it
    straight from external JSON, so a non-string must never reach the callers'
    ``", ".join``.
    """
    used: list[tuple[int, str | None]] = [
        (u["slot_id"], u.get("type")) for u in filament_usage if u.get("used_g", 0) > 0 and u.get("slot_id") is not None
    ]
    if not used:
        return None

    spool_material: dict[int, str] = {}
    for r in results:
        slot_id = r.get("slot_id")
        material = r.get("material")
        if slot_id is not None and isinstance(material, str) and material.strip():
            spool_material.setdefault(slot_id, material.strip())

    ordered: list[str] = []
    for slot_id, mf_type in sorted(used, key=lambda x: x[0]):
        material = spool_material.get(slot_id) or (mf_type.strip() if isinstance(mf_type, str) else None)
        if material and material not in ordered:
            ordered.append(material)
    return ordered or None


def _match_slots_by_color(
    filament_usage: list[dict],
    ams_raw: dict | list | None,
) -> list[int] | None:
    """Match 3MF filament slots to AMS trays by color.

    Fallback mapping for printers that don't provide the MQTT mapping field
    or request topic subscription (e.g. A1, A1 Mini, P1S, P2S).

    Compares the 3MF slicer filament color (per slot) against each AMS tray's
    color to find a unique match. Only returns a mapping if every used slot
    matches exactly one tray (no ambiguity).

    Args:
        filament_usage: List of 3MF slot dicts with 'slot_id', 'color', 'type'
        ams_raw: raw_data["ams"] dict or list from printer state

    Returns:
        List of global tray IDs indexed by slicer slot (0-based), or None.
    """
    if not filament_usage or not ams_raw:
        return None

    ams_data = ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw if isinstance(ams_raw, list) else []
    if not ams_data:
        return None

    # Build map of normalized color → list of global tray IDs
    color_to_trays: dict[str, list[int]] = {}
    for ams_unit in ams_data:
        ams_id = int(ams_unit.get("id", 0))
        pair = unit_type(ams_unit)
        for tray in ams_unit.get("tray", []):
            tray_id = int(tray.get("id", 0))
            tray_color = tray.get("tray_color", "")
            tray_type = tray.get("tray_type", "")
            if not tray_color or not tray_type:
                continue
            # Normalize AMS color: strip alpha (last 2 chars), lowercase
            norm = tray_color[:6].lower() if len(tray_color) >= 6 else tray_color.lower()
            global_id = global_tray_id(ams_id, tray_id, pair[1] if pair else None)
            color_to_trays.setdefault(norm, []).append(global_id)

    if not color_to_trays:
        return None

    # Find max slot_id to size the result array
    max_slot = max(u.get("slot_id", 0) for u in filament_usage)
    if max_slot <= 0:
        return None

    result = [-1] * max_slot
    used_trays: set[int] = set()

    for usage in filament_usage:
        slot_id = usage.get("slot_id", 0)
        if slot_id <= 0:
            continue
        slot_color = usage.get("color", "").lstrip("#").lower()
        if len(slot_color) < 6:
            return None  # Can't match without a valid color

        slot_color = slot_color[:6]  # Strip alpha if present
        candidates = color_to_trays.get(slot_color, [])
        # Filter out trays already claimed by another slot
        available = [t for t in candidates if t not in used_trays]

        if len(available) != 1:
            # Ambiguous (multiple trays with same color) or no match
            return None

        result[slot_id - 1] = available[0]
        used_trays.add(available[0])

    # Only return if at least one valid mapping exists
    if all(v < 0 for v in result):
        return None

    logger.info("[UsageTracker] Color-matched slot_to_tray: %s", result)
    return result


@dataclass
class PrintSession:
    printer_id: int
    print_name: str
    started_at: datetime
    tray_remain_start: dict[tuple[int, int], int] = field(default_factory=dict)
    # RFID uuid per slot at print start — the remain-delta's spool-swap gate
    # (parity with the Spoolman delta): a changed uuid means a different
    # physical reel, and the delta must not be billed to the snapshot's spool.
    tray_uuid_start: dict[tuple[int, int], str] = field(default_factory=dict)
    # tray_now at print start (correct value, unlike at completion where it's 255)
    tray_now_at_start: int = -1
    # Snapshot of spool assignments at print start: {(ams_id, tray_id): spool_id}
    # Prevents usage loss when on_ams_change unlinks a spool mid-print
    spool_assignments: dict[tuple[int, int], int] = field(default_factory=dict)
    # Slicer slot -> global tray as DISPATCHED. Kept because the live MQTT
    # ``mapping`` field is not a substitute: AMS filament backup rewrites it to
    # the substitute tray when a spool runs dry, so read at completion it names
    # the tray that finished the print rather than the one the slicer assigned.
    ams_mapping: list[int] | None = None
    # The ``recovery_identity`` of the archive this session's start bound -- see ``session_belongs_to``.
    archive_identity: str | None = None
    # True for every session an owner-aware start made, persisted with it (``owner_tracked``), so it survives
    # a restore -- in Spoolman mode too, where no in-memory session exists (Codex USO-3). Without an
    # ``archive_identity`` it is a start no archive has claimed: nothing proves its execution.
    owner_tracked: bool = False
    # What stood in each tray at the start (G03 §H8, ``usage_attribution.start_tray_snapshot``); None for a
    # session persisted before m308.
    tray_snapshot_start: dict | None = None


def session_belongs_to(session: PrintSession, *, archive_identity: str | None, archive_print_name: str | None) -> bool:
    """Whether ``session`` may lend its start context to the execution ``archive_identity`` names.

    A name is no proof (GH #115, Codex review USN-1). After a power cycle an A1 mini reports ``X.3mf`` for
    the ``X`` it echoed at start, and printers fold spaces into underscores. Two different prints can share
    a folded, truncated or legacy name. So:

    - a session stamped with its archive belongs to that execution and to no other, whatever the names;
    - a session an owner-aware start made, which no archive has claimed, is unproven and never lent;
    - only an unstamped session from a row an earlier version wrote keeps the old rule: the name exactly as
      recorded.
    """
    if session.archive_identity is not None:
        return archive_identity is not None and session.archive_identity == archive_identity
    if session.owner_tracked:
        return False
    return not session.print_name or not archive_print_name or session.print_name == archive_print_name


@dataclass(frozen=True)
class PersistedSessionSnapshot:
    """One read of the persisted row: what a decision about it was made on, and the key to act on that row only."""

    print_name: str
    started_at: datetime  # as stored: naive UTC
    archive_identity: str | None
    owner_tracked: bool

    def matches(self, row) -> bool:
        return (
            row is not None
            and row.started_at == self.started_at
            and row.archive_identity == self.archive_identity
            and bool(row.owner_tracked) == self.owner_tracked
        )


# Module-level storage, keyed by printer_id. Mirrored to the
# ``active_print_sessions`` table so a restart mid-print doesn't lose the
# context — see ``persist_session`` / ``restore_session``.
_active_sessions: dict[int, PrintSession] = {}

# Serialises the read-modify-write on the persisted tray-change log, per printer.
_tray_change_locks: dict[int, asyncio.Lock] = {}

# Printers whose finished print is being closed out: one token per completion still running. Process memory
# only -- a restart starts with none -- and a token leaves with its own completion (``completion_in_progress``).
_completing: dict[int, set[object]] = {}


@contextmanager
def completion_in_progress(printer_id: int):
    """Mark ``printer_id`` as "its finished print is not booked yet" for the length of the block.

    The printer already says FINISH and the session may have left memory, but the print's filament is still
    to be charged -- by this tracker, or by the Spoolman report minutes later, after the swap macro. The mark
    gates nothing but the remain% weight sync (``print_is_unbooked``); it never changes what is charged.
    It ends with the block however the block ends (return, exception, cancellation), and the next print
    start on the printer drops whatever is left.
    """
    token = object()
    _completing.setdefault(printer_id, set()).add(token)
    try:
        yield
    finally:
        tokens = _completing.get(printer_id)
        if tokens is not None:
            tokens.discard(token)
            if not tokens:
                _completing.pop(printer_id, None)


def completion_is_running(printer_id: int) -> bool:
    """Whether a completion of this printer's print has begun and not ended (``completion_in_progress``)."""
    return printer_id in _completing


def print_is_unbooked(printer_id: int, printer_state) -> bool:
    """Whether a print on this printer still has filament to charge -- the one question every remain%
    weight sync asks before it writes (the automatic one, the Spoolman tagged-spool one, both Sync buttons).

    True for a registered session, for a printer that reports RUNNING or PAUSE (a restart may have restored
    no session; Spoolman mode never registers one), and while a completion is closing the print out.
    ``printer_state`` is the printer's live status object, or None when there is none.
    """
    if printer_id in _active_sessions or printer_id in _completing:
        return True
    return (getattr(printer_state, "state", "") or "").upper() in ("RUNNING", "PAUSE")


def _tray_key_to_str(key: tuple[int, int]) -> str:
    return f"{key[0]}-{key[1]}"


def _tray_key_from_str(key: str) -> tuple[int, int] | None:
    ams_str, _, tray_str = key.partition("-")
    try:
        return int(ams_str), int(tray_str)
    except ValueError:
        return None


def _tray_map_to_json(mapping: dict[tuple[int, int], int]) -> dict[str, int]:
    return {_tray_key_to_str(k): v for k, v in mapping.items()}


def _tray_map_from_json(mapping: dict | None) -> dict[tuple[int, int], int]:
    result: dict[tuple[int, int], int] = {}
    for raw_key, value in (mapping or {}).items():
        key = _tray_key_from_str(str(raw_key))
        if key is not None and isinstance(value, int):
            result[key] = value
    return result


async def persist_session(
    db: AsyncSession,
    session: PrintSession,
    tray_change_log: list | None = None,
) -> None:
    """Mirror ``session`` into ``active_print_sessions`` for restart recovery.

    Overwrites any existing row for the printer: a printer runs one print at a
    time, and a row left behind by a completion we never saw must not outlive
    the next print start.
    """
    from backend.app.models.active_print_session import ActivePrintSession

    row = await db.get(ActivePrintSession, session.printer_id)
    if row is None:
        row = ActivePrintSession(printer_id=session.printer_id)
        db.add(row)

    row.print_name = session.print_name or ""
    row.started_at = session.started_at.replace(tzinfo=None)
    row.tray_now_at_start = session.tray_now_at_start
    row.ams_mapping = list(session.ams_mapping) if session.ams_mapping else None
    row.spool_assignments = _tray_map_to_json(session.spool_assignments) or None
    # Combined per-slot value {"remain", "uuid"} when the uuid is known —
    # SAME column, richer value; readers accept the legacy bare int too.
    remain_json: dict[str, object] = {}
    for key, remain in session.tray_remain_start.items():
        uuid = session.tray_uuid_start.get(key)
        remain_json[_tray_key_to_str(key)] = {"remain": remain, "uuid": uuid} if uuid else remain
    row.tray_remain_start = remain_json or None
    row.tray_change_log = [list(entry) for entry in (tray_change_log or [])] or None
    row.archive_identity = session.archive_identity
    row.owner_tracked = session.owner_tracked
    row.tray_snapshot_start = session.tray_snapshot_start

    await db.commit()


async def claim_session(db: AsyncSession, printer_id: int, *, started_at: datetime, archive_identity: str) -> bool:
    """Stamp the session a start created with the archive that start bound (GH #115).

    Only that session: the one whose ``started_at`` the caller captured and which no archive has claimed
    yet. A newer start's session is never stamped with an older archive. The row and the in-memory session
    are stamped separately; each condition holds for itself. True when the row was stamped.
    """
    from sqlalchemy import update

    from backend.app.models.active_print_session import ActivePrintSession

    session = _active_sessions.get(printer_id)
    if session is not None and session.started_at == started_at and session.archive_identity is None:
        session.archive_identity = archive_identity
    result = await db.execute(
        update(ActivePrintSession)
        .where(
            ActivePrintSession.printer_id == printer_id,
            ActivePrintSession.started_at == started_at.replace(tzinfo=None),
            ActivePrintSession.archive_identity.is_(None),
        )
        .values(archive_identity=archive_identity)
    )
    await db.commit()
    return bool(result.rowcount)


async def record_tray_change(db: AsyncSession, printer_id: int, tray_global: int, layer_num: int) -> None:
    """Append one tray change to the persisted log.

    No-op when no print-start row exists — a tray change outside a tracked
    print has nothing to attribute.
    """
    from backend.app.models.active_print_session import ActivePrintSession

    # Read-modify-write on a JSON column: two changes close together (a runout
    # parks the extruder and the backup tray loads moments later) would
    # otherwise race and drop a segment boundary.
    async with _tray_change_locks.setdefault(printer_id, asyncio.Lock()):
        row = await db.get(ActivePrintSession, printer_id)
        if row is None:
            return

        log = [list(entry) for entry in (row.tray_change_log or [])]
        entry = [tray_global, layer_num]
        if log and log[-1] == entry:
            # Print start seeds the log from PrinterState, which may already
            # hold a change this callback is also reporting.
            return
        log.append(entry)
        row.tray_change_log = log
        await db.commit()


async def record_tray_change_event(db: AsyncSession, printer_id: int, tray_global: int, layer_num: int) -> None:
    """Journal a mid-print tray change (m153 successor of ``record_tray_change``).

    Appends to ``print_usage_events`` with the assigned spool ids FROZEN at
    this moment — completion attributes segments from the row, not from a
    later lookup. Dropped when the printer has no active archive (nothing to
    anchor to) and deduped against an identical immediately-preceding entry
    (print start seeds the log from PrinterState, which may already hold the
    change this callback is reporting).
    """
    from backend.app.services.print_usage_journal import active_archive_id, freeze_spool_ids, record_tray_change

    archive_id = await active_archive_id(db, printer_id)
    if archive_id is None:
        return
    # A restart seed's replay is written by the journal lock, with the reels it named (F3).
    ids = await freeze_spool_ids(db, printer_id, tray_global)
    if await record_tray_change(
        db, printer_id=printer_id, archive_id=archive_id, tray=tray_global, layer_num=layer_num, ids=ids
    ):
        await db.commit()


async def _journal_print_start(db: AsyncSession, printer_id: int, state) -> None:
    """Seed the journal with the print's opening tray as an EVENT_START row."""
    from backend.app.models.print_usage_event import EVENT_START
    from backend.app.services.print_usage_journal import active_archive_id, freeze_spool_ids, record_event

    archive_id = await active_archive_id(db, printer_id)
    if archive_id is None:
        return

    seed_log = getattr(state, "tray_change_log", None) or []
    tray: int | None = None
    if seed_log:
        tray = seed_log[0][0]
    elif names_loaded_source(getattr(state, "tray_now", 255), state):
        # 255 too, when a direct rack's snow said PrintTool 1's input is loaded.
        tray = state.tray_now

    spool_id = spoolman_spool_id = None
    if tray is not None:
        spool_id, spoolman_spool_id = await freeze_spool_ids(db, printer_id, tray)
    await record_event(
        db,
        printer_id=printer_id,
        archive_id=archive_id,
        layer_num=0,
        event=EVENT_START,
        global_tray_id=tray,
        spool_id=spool_id,
        spoolman_spool_id=spoolman_spool_id,
    )


async def get_persisted_print_name(db: AsyncSession, printer_id: int) -> str | None:
    """Print name on the persisted row, for identity-checking a restored session."""
    from backend.app.models.active_print_session import ActivePrintSession

    row = await db.get(ActivePrintSession, printer_id)
    return row.print_name if row is not None else None


async def read_persisted_snapshot(db: AsyncSession, printer_id: int) -> PersistedSessionSnapshot | None:
    """The persisted row as the database holds it now -- a plain SELECT, never the session's identity map."""
    from sqlalchemy import select

    from backend.app.models.active_print_session import ActivePrintSession as S

    row = (
        await db.execute(
            select(S.print_name, S.started_at, S.archive_identity, S.owner_tracked).where(S.printer_id == printer_id)
        )
    ).one_or_none()
    if row is None:
        return None
    return PersistedSessionSnapshot(row.print_name or "", row.started_at, row.archive_identity, bool(row.owner_tracked))


async def clear_persisted_snapshot(db: AsyncSession, printer_id: int, snapshot: PersistedSessionSnapshot) -> bool:
    """Drop the persisted row only if it is still the one ``snapshot`` read (Codex USO-1).

    A decision taken on that read must not delete a row a newer start wrote meanwhile. False when the row
    changed or went: the caller decides again on what is there now.
    """
    from sqlalchemy import delete, or_

    from backend.app.models.active_print_session import ActivePrintSession as S

    owner = (
        S.archive_identity.is_(None)
        if snapshot.archive_identity is None
        else S.archive_identity == snapshot.archive_identity
    )
    tracked = (
        S.owner_tracked.is_(True)
        if snapshot.owner_tracked
        else or_(S.owner_tracked.is_(None), S.owner_tracked.is_(False))
    )
    result = await db.execute(
        delete(S).where(S.printer_id == printer_id, S.started_at == snapshot.started_at, owner, tracked)
    )
    await db.commit()
    return bool(result.rowcount)


async def restore_session(
    db: AsyncSession,
    printer_id: int,
    register_active: bool = True,
    expect: PersistedSessionSnapshot | None = None,
) -> list[list[int]] | None:
    """Rebuild the in-memory session for ``printer_id`` from the persisted row.

    Returns the persisted tray-change log so the caller can put it back on
    ``PrinterState``, or None when there is nothing to restore.

    ``register_active=False`` returns the log without publishing the session to
    ``_active_sessions`` — for Spoolman users, who need the tray-change log
    restored but whose remain%-sync must not be suppressed by it (see
    ``on_print_start``).

    ``expect`` restores only the row a caller's decision was made on: a row a
    newer start wrote since is left alone, and None is returned (Codex USO-1).
    """
    from backend.app.models.active_print_session import ActivePrintSession

    row = await db.get(ActivePrintSession, printer_id, populate_existing=expect is not None)
    if row is None or (expect is not None and not expect.matches(row)):
        return None

    started_at = row.started_at
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)

    tray_remain_start: dict[tuple[int, int], int] = {}
    tray_uuid_start: dict[tuple[int, int], str] = {}
    for raw_key, value in (row.tray_remain_start or {}).items():
        key = _tray_key_from_str(str(raw_key))
        if key is None:
            continue
        if isinstance(value, dict):
            remain = value.get("remain")
            if isinstance(remain, int):
                tray_remain_start[key] = remain
            uuid = value.get("uuid")
            if isinstance(uuid, str) and uuid:
                tray_uuid_start[key] = uuid
        elif isinstance(value, int):  # legacy bare-int rows
            tray_remain_start[key] = value

    session = PrintSession(
        printer_id=printer_id,
        print_name=row.print_name or "",
        started_at=started_at,
        tray_remain_start=tray_remain_start,
        tray_uuid_start=tray_uuid_start,
        tray_now_at_start=row.tray_now_at_start,
        spool_assignments=_tray_map_from_json(row.spool_assignments),
        # A row stored before the AMS-HT fold can hold its tray as ``ams_id * 4``.
        ams_mapping=ams_ht_from_flat_mapping(list(row.ams_mapping)) if row.ams_mapping else None,
        archive_identity=row.archive_identity,
        owner_tracked=bool(row.owner_tracked),
        tray_snapshot_start=row.tray_snapshot_start if isinstance(row.tray_snapshot_start, dict) else None,
    )
    if register_active:
        _active_sessions[printer_id] = session

    # Journal-first: the events table is the tray log's home since m153. The
    # JSON column is a one-release read fallback for a print that was already
    # running when the upgrade landed (written by the old binary).
    log: list[list[int]] = []
    try:
        from backend.app.models.print_usage_event import EVENT_START, EVENT_TRAY_CHANGE
        from backend.app.services.print_usage_journal import active_archive_id, load_events

        archive_id = await active_archive_id(db, printer_id)
        if archive_id is not None:
            events = await load_events(db, printer_id, archive_id)
            for e in events:
                if e.event not in (EVENT_START, EVENT_TRAY_CHANGE) or e.global_tray_id is None:
                    continue
                # A row naming the tray already current is not a change —
                # collapse it. Two same-tray entries would make the completion
                # split charge the first segment and silently drop the second
                # (handled_trays skips a repeated (ams,tray)), vanishing the
                # tail of the print from the books (X2D, 2026-08-24). A real
                # sandwich (A→B→A) has no consecutive duplicates.
                if log and log[-1][0] == e.global_tray_id:
                    continue
                log.append([e.global_tray_id, e.layer_num])
    except Exception:
        logger.exception("[UsageTracker] Journal read failed during restore for printer %d", printer_id)
    if not log:
        log = [list(entry) for entry in (row.tray_change_log or [])]
    logger.info(
        "[UsageTracker] Restored print session for printer %d: ams_mapping=%s, %d assignments, tray_change_log=%s",
        printer_id,
        row.ams_mapping,
        len(row.spool_assignments or {}),
        log,
    )
    return log


async def start_snapshot_of(db: AsyncSession, printer_id: int, archive_identity: str | None) -> dict | None:
    """The start snapshot of the execution ``archive_identity`` names, from its persisted row (G03 §H8).

    The Spoolman writer keeps no in-memory session, so it reads the row -- but only one stamped with this
    execution: a row a newer start wrote meanwhile is another print's. None without an identity, a row of
    another execution, or a row written before m308.
    """
    if not archive_identity:
        return None
    from backend.app.models.active_print_session import ActivePrintSession as S

    value = (
        await db.execute(
            select(S.tray_snapshot_start).where(S.printer_id == printer_id, S.archive_identity == archive_identity)
        )
    ).scalar_one_or_none()
    return value if isinstance(value, dict) else None


def _capture_start_snapshot(printer_id: int, state, printer_manager, start_seen: bool) -> dict | None:
    """``usage_attribution.start_tray_snapshot`` of the printer as it stands at the start boundary."""
    from backend.app.services.print_usage_journal import slot_presence_by_tray
    from backend.app.services.printer_manager import rack_state_of, tray_layout_of
    from backend.app.utils.usage_attribution import start_tray_snapshot

    try:
        client = printer_manager.get_client(printer_id) if hasattr(printer_manager, "get_client") else None
        extruder_map = getattr(state, "ams_extruder_map", None)
        fila_switch = getattr(state, "fila_switch", None)
        return start_tray_snapshot(
            state.raw_data,
            start_seen=start_seen,
            presence=slot_presence_by_tray(state.raw_data),
            layout=tray_layout_of(printer_id, printer_manager),
            rack=rack_state_of(printer_id, printer_manager),
            extruder_map=extruder_map if isinstance(extruder_map, dict) else None,
            dual_nozzle=getattr(client, "dual_nozzle", False) is True,
            fts_installed=getattr(fila_switch, "installed", False) is True,
        )
    except Exception:
        logger.exception("[UsageTracker] Start tray snapshot failed for printer %d", printer_id)
        return None


async def clear_persisted_session(db: AsyncSession, printer_id: int) -> None:
    """Drop the persisted print-start row once the print is closed out."""
    from backend.app.models.active_print_session import ActivePrintSession

    row = await db.get(ActivePrintSession, printer_id)
    if row is not None:
        await db.delete(row)
        await db.commit()


async def clear_persisted_session_of(db: AsyncSession, printer_id: int, archive_identity: str | None) -> bool:
    """Drop the printer's persisted row only if it is the session of the execution ``archive_identity`` names.

    One statement, so it still addresses that session after the caller's awaits. A newer start's row (another
    identity, or none yet) is left alone. An unstamped row proves no owner and is overwritten by the next
    start. True when a row went.
    """
    if not archive_identity:
        return False
    from sqlalchemy import delete

    from backend.app.models.active_print_session import ActivePrintSession

    result = await db.execute(
        delete(ActivePrintSession).where(
            ActivePrintSession.printer_id == printer_id,
            ActivePrintSession.archive_identity == archive_identity,
        )
    )
    await db.commit()
    return bool(result.rowcount)


def discard_active_session_of(printer_id: int, archive_identity: str | None) -> bool:
    """Forget only this execution's in-memory session, without accounting or touching durable context."""
    session = _active_sessions.get(printer_id)
    if not archive_identity or session is None or session.archive_identity != archive_identity:
        return False
    del _active_sessions[printer_id]
    return True


async def forget_finished_session(
    db: AsyncSession,
    printer_id: int,
    archive_identity: str | None,
    *,
    still_current: Callable[[], bool],
) -> None:
    """Forget a finished print's start context, in memory and on disk, once both writers have read it.

    The live end calls this for every print, after the Spoolman report too: the context is captured for
    both backends, only the internal tracker's ``on_print_complete`` pops it, and the Spoolman writer reads
    the start tray snapshot from the row (G03 §H8).

    By the print's identity, never by printer: the Spoolman report does network I/O after the queue has
    freed the printer, and a newer start may have written its own row and session by then. A print with no
    identity (no bound run, no proven archive) is forgotten by printer only while ``still_current`` -- the
    completion's effect token -- says no newer start was seen. The row is read first; then, with no await
    in between, the fence is asked and the memory cleared; then only the row that was read goes. A start that
    wrote its row before the read has moved the fence on; one that writes after it has another
    ``started_at``. The tray-change lock goes only with this print's session.
    """
    if archive_identity:
        if discard_active_session_of(printer_id, archive_identity):
            _tray_change_locks.pop(printer_id, None)
        await clear_persisted_session_of(db, printer_id, archive_identity)
        return
    snapshot = await read_persisted_snapshot(db, printer_id)
    if not still_current():
        return
    _active_sessions.pop(printer_id, None)
    _tray_change_locks.pop(printer_id, None)
    if snapshot is not None:
        await clear_persisted_snapshot(db, printer_id, snapshot)


def _to_epoch_seconds(value: datetime | None) -> float | None:
    """Convert datetime to epoch seconds, assuming UTC for naive values."""
    if value is None:
        return None
    dt = value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def actual_filament_grams(tracked_grams: float, estimate: float | None, *, stopped_progress: float | None) -> float:
    """Filament weight to store on the archive after an inventory writer's booking.

    The archive's weight is the print's own, never the inventory's (owner 2026-12-12): a completed
    print's slicer estimate, a stopped one's weight up to where it stopped
    (``printed_weight.settle_stopped_print``, written before the booking). It stands whatever the
    spools were charged -- a slot with no spool in the inventory printed all the same.

    A print that stopped before its first layer (``stopped_progress`` 0) weighs 0 g, whatever the
    loading and purging took off a spool. Otherwise a weight of 0 is no figure, as a missing one: a
    print whose 3MF never arrived, or whose file names no weight, takes the tracked weight -- the only
    one there is, whatever the status (audit D6).
    """
    if stopped_progress == 0:
        return 0.0
    if estimate:
        return estimate
    return round(tracked_grams, 1) if tracked_grams > 0 else 0.0


# Same default the Inventory page uses when the global setting is unset, so a
# spool the UI paints as low is exactly the one that warns.
_DEFAULT_LOW_STOCK_THRESHOLD = 20.0


def _global_tray_id(ams_id: int, tray_id: int) -> int:
    """``(ams_id, tray_id)`` → global tray ID.

    The exact inverse of the decomposition this module already does in the 3MF
    paths, and it is not ``ams_id * 4 + tray_id`` across the board: an AMS-HT
    unit holds one spool and *is* its own global ID, and the external spools sit
    at 254/255 behind a sentinel ams_id. Getting this wrong doesn't fail loudly —
    it just labels an HT spool as some nonexistent slot in the warning.
    ``utils/tray_ids.global_tray_id``: a rack AMS and a direct rack's inputs too.
    """
    return global_tray_id(ams_id, tray_id)


async def _global_low_stock_threshold(db: AsyncSession) -> float:
    from backend.app.models.settings import Settings

    raw = (await db.execute(select(Settings.value).where(Settings.key == "low_stock_threshold"))).scalar_one_or_none()
    if raw is None:
        return _DEFAULT_LOW_STOCK_THRESHOLD
    try:
        return float(raw)
    except (TypeError, ValueError):
        return _DEFAULT_LOW_STOCK_THRESHOLD


async def _warn_if_low_stock(db: AsyncSession, spool: Spool, printer_id: int, global_tray_id: int) -> None:
    """Fire ``filament_low`` once per run-down, right after consumption lands.

    Called from every path that writes ``weight_used``, straight after the write,
    so the number in the message is the one now stored. It is safe to call more
    than once for the same spool in one pass — the flag makes every call after
    the first a no-op.

    The arithmetic deliberately mirrors the Inventory page exactly (remaining =
    ``label_weight - weight_used`` clamped at 0, strict ``<`` against the
    per-spool override or the global setting, archived spools ignored). A
    notification that disagrees with what the page shows is worse than none.
    """
    from backend.app.models.printer import Printer
    from backend.app.services.notification_service import notification_service

    # The one place slot labels are built (A1 / Ext-L / HT-A / Lite-3). Imported
    # rather than re-derived — a second numbering scheme in notifications is how
    # "slot 3" comes to mean two different trays.
    from backend.app.services.spool_assignment_notifications import _slot_label_from_global_tray

    if spool.archived_at is not None:
        return
    label = spool.label_weight or 0
    if label <= 0:
        return

    remaining = max(0.0, label - (spool.weight_used or 0))
    remaining_pct = remaining / label * 100.0
    threshold = spool.low_stock_threshold_pct
    if threshold is None:
        threshold = await _global_low_stock_threshold(db)

    if remaining_pct >= threshold:
        # Back above the line — a refill, or a usage reset. Re-arm so the next
        # run-down is announced.
        spool.low_stock_notified = False
        return
    if spool.low_stock_notified:
        return

    spool.low_stock_notified = True
    printer_name = (
        await db.execute(select(Printer.name).where(Printer.id == printer_id))
    ).scalar_one_or_none() or "Unknown"
    from backend.app.services.mqtt_relay import mqtt_relay

    slot_layout = _printer_layout(None, printer_id)
    await mqtt_relay.on_filament_low(
        printer_id,
        _slot_label_from_global_tray(global_tray_id, slot_layout),
        int(remaining_pct),
        color=spool.color_name,
        spool_id=spool.id,
    )
    try:
        await notification_service.on_filament_low(
            printer_id=printer_id,
            printer_name=printer_name,
            slot=_slot_label_from_global_tray(global_tray_id, slot_layout),
            remaining_percent=int(remaining_pct),
            db=db,
            color=spool.color_name,
        )
    except Exception:
        # Tracking consumption is the job; announcing it is not allowed to lose
        # the write that just happened.
        logger.exception("[UsageTracker] filament_low notification failed for spool %s", spool.id)


async def warn_if_low_stock_in_slot(db: AsyncSession, spool: Spool) -> None:
    """Announce a spool that is ALREADY low, without waiting for a print to use it.

    For the two moments that are not consumption: a spool is put into a slot, or
    its weight is corrected by hand. Until now a spool below its threshold stayed
    silent until the next print booked usage against it -- which is after the
    operator could still have swapped it. Asked of a spool that sits in a slot;
    one on a shelf is the Inventory page's and the stock alerts' business.

    The same rule and the same persisted flag as ``_warn_if_low_stock``, so it
    announces a run-down once whichever path sees it first. Never raises: the
    assignment or the edit it follows must not fail on an announcement.
    """
    from backend.app.models.spool_assignment import SpoolAssignment

    try:
        slot = (
            await db.execute(
                select(SpoolAssignment.printer_id, SpoolAssignment.ams_id, SpoolAssignment.tray_id)
                .where(SpoolAssignment.spool_id == spool.id)
                .order_by(SpoolAssignment.id.desc())
                .limit(1)
            )
        ).first()
        if slot is None:
            return
        await _warn_if_low_stock(db, spool, slot.printer_id, _global_tray_id(slot.ams_id, slot.tray_id))
    except Exception:
        logger.exception("[UsageTracker] low-stock check on assignment failed for spool %s", spool.id)


def journal_touched_trays(events: list) -> set[int]:
    """Every tray the journal names — excluded from the remain%-delta path.

    Belt-and-braces against the multicolour double-count: a substitute tray
    that fed part of the print appears here (tray_change / runout /
    spool_loaded), so Path 2 must not charge its remain-delta on top of
    whatever Path 1 attributed."""
    return {e.global_tray_id for e in (events or []) if e.global_tray_id is not None}


def loaded_trays_in_slicer_order(lookup: dict, presence: dict[int, bool]) -> list[int]:
    """Global tray ids in the order the slicer numbers its filament slots.

    BambuStudio compacts the list — its slot N is the Nth tray the machine
    OFFERS, not the Nth physical position, so an empty AMS slot must not take a
    number (#1607: a "3 loaded + 1 empty + external" layout sent the slicer's
    4th filament into the empty slot and the external's usage went unrecorded).

    ⚠️ **"Offered" means the presence sensor, not a known filament type.** BS
    filters on ``is_exists`` — ``DevMapping.cpp`` refuses a mapping into a slot
    that is not there, and the mapping pick list is built the same way — so a
    slot holding an unlabelled reel (no RFID, never configured) IS counted by
    the slicer while carrying no ``tray_type``. Filtering on the type instead
    dropped it and shifted every later slot down one, charging the print to the
    wrong spool. A slot with no presence reading (external holders have no bit;
    an old push may carry none) falls back to the type, which is all there is.
    """
    return sorted(gid for gid, info in lookup.items() if presence.get(gid, bool(info.get("tray_type"))))


def journal_boundaries_for_tray(
    events: list, global_tray_id: int, search=None
) -> list[tuple[int, int | None, int | None]]:
    """Spool-change boundaries for ONE tray: ``[(start_layer, spool_id, spoolman_id)]``.

    ``search`` (``usage_attribution.JournalSearch``) is a multi-filament print's H3 rule (G03
    §H3): a backup is a candidate tray — the runout tray's feed path, no other fed slot's mapped
    tray — in the rescue's start, ``moved_elsewhere`` and an episode's backup alike, and an
    episode's backup is the peak the slot plan judged. None (a single-filament print): as before.

    Handles MULTIPLE runout episodes of the same tray in one print (two short
    reels back-to-back is real). Per episode, in event order: the origin runs
    to the runout layer; the follow-on feeder is the same-tray ``spool_loaded``
    (refill), the backup tray's frozen spool (autoswitch: the first tray_change
    to ANOTHER tray at the runout layer), or ``None`` when it can't be named
    (charged to nothing rather than guessed). An ``ambiguous`` runout is a
    boundary only when a replacement was demonstrably loaded; a runout with no
    follow-on keeps its own spool — the zero correction closes it at
    label_weight regardless. Empty/single-segment results mean "no split".

    A runout tail of this tray (post-rebuild F-R4) is one unit of its own, in journal
    order with the runouts: the old reel feeds to the layer the feed came back
    (``feed_return``), the reel bound then from there; an assignment during the tail is
    identity only, and the tail's own runout is its end, not a reel change
    (``usage_attribution.tail_identity_changes``).
    """
    from backend.app.models.print_usage_event import (
        EVENT_RUNOUT,
        EVENT_SPOOL_LOADED,
        EVENT_START,
        EVENT_TRAY_CHANGE,
        KIND_AMBIGUOUS,
        KIND_AUTOSWITCH,
        KIND_MANUAL,
    )
    from backend.app.services.print_usage_journal import TailEpisode, tail_episodes
    from backend.app.utils.usage_attribution import tail_identity_changes, tail_owned_ids

    all_events = without_stale_refill_runouts(events)
    episodes = tail_episodes(all_events, global_tray_id)
    owned = tail_owned_ids(all_events, episodes)
    events = [e for e in all_events if e.id not in owned]
    runouts = [e for e in events if e.event == EVENT_RUNOUT and e.global_tray_id == global_tray_id]
    if not runouts and not episodes:
        return []

    # ── The backup that took over BEFORE the first layer ──────────────────
    # When the AMS backs up away from an empty mapped slot at print start,
    # ``tray_now`` is ALREADY the backup by the time the journal's ``start``
    # lands, so no ``tray_change`` ever fires and the autoswitch branch below
    # has nothing to name the feeder with. Measured live (printer 1,
    # 2026-08-30/31): six prints in a row charged nobody — 939 g — while the
    # journal's own start event said "this print began feeding from tray 3,
    # spool 291" the whole time. A mapped tray that never held a spool owns no
    # share of the print, so the feeder owns all of it.
    # Deliberately narrow: a tray with its own spool really did feed part of
    # the print, and a ``tray_change`` to another tray is stronger evidence
    # than the start — both keep the per-episode loop below.
    if runouts and all(r.spool_id is None for r in runouts) and any(r.kind == KIND_AUTOSWITCH for r in runouts):
        # ⚠️ Scoped to the runout's own window — the SAME window the per-episode
        # backup lookup below searches (after the runout, at its layer or the
        # next). Asked of the whole print instead, an ordinary tray change 60
        # layers later disarmed this rescue while offering no backup in its
        # place, and the print was charged to nobody — or, once the operator
        # filled the empty slot, to a reel that had never fed a gram. The guard
        # must not be wider than the evidence it defers to.
        moved_elsewhere = any(
            e.event == EVENT_TRAY_CHANGE
            and e.global_tray_id is not None
            and e.global_tray_id != global_tray_id
            and (search is None or search.is_candidate(e.global_tray_id, global_tray_id))
            and any(e.id > r.id and e.layer_num <= r.layer_num + 1 for r in runouts)
            for e in events
        )
        start = next((e for e in events if e.event == EVENT_START), None)
        if (
            not moved_elsewhere
            and start is not None
            and start.spool_id is not None
            and start.global_tray_id is not None
            and start.global_tray_id != global_tray_id
            and (search is None or search.is_candidate(start.global_tray_id, global_tray_id))
        ):
            return [(0, start.spool_id, start.spoolman_spool_id)]

    loads = [e for e in events if e.event == EVENT_SPOOL_LOADED and e.global_tray_id == global_tray_id]

    # Runouts and tail episodes, in journal order: each hands the tray on from where it is.
    units = sorted(
        [(r.id, r) for r in runouts] + [(ep.start.id, ep) for ep in episodes],
        key=lambda unit: unit[0],
    )
    opener = units[0][1].start if isinstance(units[0][1], TailEpisode) else units[0][1]
    segments: list[tuple[int, int | None, int | None]] = [(0, opener.spool_id, opener.spoolman_spool_id)]
    for idx, (_unit_id, unit) in enumerate(units):
        if isinstance(unit, TailEpisode):
            segments.extend(
                (layer, spool, spoolman) for layer, spool, spoolman, _ in tail_identity_changes(unit, all_events)
            )
            continue
        runout = unit
        next_unit_id = units[idx + 1][0] if idx + 1 < len(units) else None
        loaded = next(
            (e for e in loads if e.id > runout.id and (next_unit_id is None or e.id < next_unit_id)),
            None,
        )
        if runout.kind in (KIND_AMBIGUOUS, KIND_MANUAL):
            # Ambiguous could equally be a jam; manual is a declared intent —
            # either way, a boundary only when the human demonstrably loaded
            # a replacement.
            if loaded is not None:
                segments.append((runout.layer_num, loaded.spool_id, loaded.spoolman_spool_id))
            continue
        # ⚠️ The backup is asked FIRST, and only an autoswitch has one. A
        # tray_change is bounded to the runout's own layer — it says who fed the
        # print from that layer; a spool_loaded can be any distance later and
        # says only that a reel now sits in the slot that emptied. Preferring
        # the looser evidence charged the segment starting at the runout layer
        # to a reel that had not been in the machine yet: printer 10, archive
        # 838, slot 3 empty at layer 0, backed up to slot 2 at layer 0, refilled
        # by hand at layer 28 — and the whole stretch booked to the layer-28
        # reel while its five sibling prints had each charged the backup.
        if runout.kind != KIND_AUTOSWITCH:
            backup = None
        elif search is not None:
            # The multi-filament rule (G03 §H3): the peak the slot plan judged, else the window's.
            from backend.app.utils.usage_attribution import h3_peak

            backup = search.peaks[runout.id] if runout.id in search.peaks else h3_peak(events, runout, search)
        else:
            backup = next(
                (
                    e
                    for e in events
                    if e.id > runout.id
                    and e.event == EVENT_TRAY_CHANGE
                    and e.global_tray_id is not None
                    and e.global_tray_id != global_tray_id
                    and e.layer_num <= runout.layer_num + 1
                ),
                None,
            )
        if backup is not None:
            segments.append((runout.layer_num, backup.spool_id, backup.spoolman_spool_id))
        elif loaded is not None:
            # Nothing backed the tray up — the refilled reel is the only feeder
            # there is (the human topped up the very tray that ran out).
            segments.append((runout.layer_num, loaded.spool_id, loaded.spoolman_spool_id))
        elif runout.kind == KIND_AUTOSWITCH:
            # The backup feeder can't be named — better an under-count on
            # the backup spool than grams on a guess; the origin zeroes out.
            segments.append((runout.layer_num, None, None))
        else:
            # Resumed without a detectable replacement — the same spool (or a
            # splice) kept feeding; the zero correction self-consistently
            # closes it at label_weight after the print rows.
            segments.append((runout.layer_num, runout.spool_id, runout.spoolman_spool_id))

    # A boundary that does not change the spool is not a boundary. Printer 5,
    # archive 822 (2026-08-31): a jam at layer 405 that the firmware escalated
    # from `ambiguous` to a definite `external` runout skipped the guard above
    # and opened a segment feeding the SAME spool, so one continuous stretch was
    # written as two history rows and read as a double charge. Merging keeps the
    # layers with the spool that laid them; only the redundant row disappears.
    # ⚠️ Never below two segments: when the journal is the ONLY thing naming
    # the spool (no live assignment), a single-segment result reads as "no
    # split" and the print is charged to nobody — a lone same-spool runout must
    # keep its pair. On a cancelled print the tail is then 0 g and the caller
    # skips it anyway.
    merged: list[tuple[int, int | None, int | None]] = []
    for seg in segments:
        if merged and seg[1] is not None and merged[-1][1] == seg[1] and merged[-1][2] == seg[2]:
            continue
        merged.append(seg)
    if len(merged) < 2:
        merged = segments

    return merged if len(merged) > 1 else []


def _autoswitch_purge_for_tray(
    events: list, global_tray_id: int, purge_grams: float, runouts: frozenset[int] | None = None
) -> float:
    """The purge grams owed to a journal-split backup segment on this tray.

    ``runouts``: only the runouts whose purge is this slot's (``SlotPlan.purge_runouts``, G03
    §H2 — once per runout, never to both slots of a shared tray); None is every runout.
    """
    from backend.app.models.print_usage_event import EVENT_RUNOUT, KIND_AUTOSWITCH

    if purge_grams <= 0 or not events:
        return 0.0
    for e in without_stale_refill_runouts(events):
        if (
            e.event == EVENT_RUNOUT
            and e.kind == KIND_AUTOSWITCH
            and e.global_tray_id == global_tray_id
            and (runouts is None or e.id in runouts)
        ):
            return purge_grams
    return 0.0


async def _zero_point_enabled(db: AsyncSession) -> bool:
    from backend.app.api.routes.settings import get_setting

    raw = await get_setting(db, "runout_zero_point_enabled")
    return raw is None or raw.lower() != "false"


async def _archive_on_runout_enabled(db: AsyncSession) -> bool:
    """Off unless the row says so — a farm opt-in, never inferred from absence.

    Deliberately the opposite default of ``_zero_point_enabled``: closing the
    books is what the accounting does; retiring the reel is a workflow choice.
    """
    from backend.app.api.routes.settings import get_setting

    raw = await get_setting(db, "runout_archive_spool_enabled")
    return raw is not None and raw.lower() == "true"


@dataclass(frozen=True)
class UnobservedRunout:
    """A runout the printer proves after the fact: input to the zero-point only, never a journal row."""

    id: int
    printer_id: int
    archive_id: int
    global_tray_id: int
    spool_id: int
    event: str
    kind: str
    spoolman_spool_id: int | None = None
    layer_num: int | None = None
    # The slot is empty: never a stale refill repeat (``without_stale_refill_runouts``).
    slot_occupied: bool = False


def unobserved_autoswitch_trays(
    *,
    journal_events: list,
    dispatched_mapping: list | None,
    raw_data: dict | None,
    layout: TrayLayout | None,
) -> list[tuple[int, int]]:
    """``(source, backup)`` trays whose reel the printer proves ran dry while nobody watched.

    BamDude was away when a reel ran out and the AMS backup took over: nothing was journaled, and the
    reconcile booked the print by the dispatched mapping, leaving the empty reel with its last grams on
    the books (X2D, 2026-12-11). For a tray the print was DISPATCHED to, the printer still tells it, and
    all of it must hold:

    * the tray's own sensor (``slot_presence_by_tray``) says it is empty now — unknown is not empty;
    * the live ``mapping`` names another tray for that filament, and that tray's sensor says it holds a
      reel: AMS backup rewrites the field when it switches mid-print, while a reel pulled after the
      print leaves it naming the tray (and a value decoded into a numbering the dispatch did not use
      names no present reel);
    * the journal holds no runout for that tray, nor a tray-less one: an observed runout owns it.

    Read from the printer as the reconcile found it; :func:`unobserved_autoswitch_runouts` names the reels.
    """
    from backend.app.models.print_usage_event import EVENT_RUNOUT
    from backend.app.services.print_usage_journal import slot_presence_by_tray

    if not dispatched_mapping or not isinstance(raw_data, dict):
        return []
    live_mapping = _decode_mqtt_mapping(raw_data.get("mapping"), layout)
    if not live_mapping or len(live_mapping) != len(dispatched_mapping):
        return []
    if any(e.event == EVENT_RUNOUT and e.global_tray_id is None for e in journal_events):
        return []
    observed = {e.global_tray_id for e in journal_events if e.event == EVENT_RUNOUT}
    presence = slot_presence_by_tray(raw_data)
    proven: list[tuple[int, int]] = []
    for source, now in zip(dispatched_mapping, live_mapping, strict=True):
        if not isinstance(source, int) or source < 0 or now < 0 or now == source:
            continue
        if presence.get(source) is not False or presence.get(now) is not True or source in observed:
            continue
        if all(source != done for done, _ in proven):
            proven.append((source, now))
    return proven


def unobserved_autoswitch_runouts(
    *,
    printer_id: int,
    archive_id: int,
    trays: list[tuple[int, int]],
    journal_events: list,
    charged: list[dict],
    layout: TrayLayout | None,
    spool_assignments: dict[tuple[int, int], int] | None,
) -> list[UnobservedRunout]:
    """The runouts of :func:`unobserved_autoswitch_trays` — for the reconcile's zero-point only.

    The reel of a tray is, in order: the reel an open runout tail of the tray froze (a reel assigned
    during the tail never ran dry, as ``record_runout`` holds); the one reel this booking charged to
    the tray (a live relink after the start wins there, and the reel closed must be the reel charged);
    the journal's own lineage; the assignment at print start. No reel named — nothing closes.

    The result only closes the reel at its label (``apply_runout_zero_corrections``). It is never a
    segmentation boundary: the layer of the switch is unknown, so the print stays charged as dispatched
    and this charges the backup nothing — any share would be a guess.
    """
    from backend.app.models.print_usage_event import (
        EVENT_RUNOUT,
        EVENT_SPOOL_LOADED,
        EVENT_START,
        EVENT_TRAY_CHANGE,
        KIND_AUTOSWITCH,
    )
    from backend.app.services.print_usage_journal import open_tail_episode

    next_id = max((e.id for e in journal_events if e.id is not None), default=0) + 1
    runouts: list[UnobservedRunout] = []
    for source, now in trays:
        key = slot_key(source, layout)
        tail = open_tail_episode(journal_events, source)
        on_tray = {
            r.get("spool_id")
            for r in charged
            if r.get("spool_id") and (r.get("ams_id"), r.get("tray_id")) == key and r.get("status") != RUNOUT_STATUS
        }
        lineage = next(
            (
                e.spool_id
                for e in reversed(journal_events)
                if e.event in (EVENT_START, EVENT_TRAY_CHANGE, EVENT_SPOOL_LOADED)
                and e.global_tray_id == source
                and e.spool_id
            ),
            None,
        )
        if tail is not None:
            spool_id = tail.start.spool_id
        elif len(on_tray) == 1:
            spool_id = next(iter(on_tray))
        else:
            spool_id = lineage or (spool_assignments or {}).get(key)
        if not spool_id:
            continue
        logger.info(
            "[UsageTracker] Unobserved runout: printer %d tray %d emptied and the printer moved to tray %d "
            "with no runout journaled — spool %d closes as run out (archive %d)",
            printer_id,
            source,
            now,
            spool_id,
            archive_id,
        )
        runouts.append(
            UnobservedRunout(
                id=next_id,
                printer_id=printer_id,
                archive_id=archive_id,
                global_tray_id=source,
                spool_id=spool_id,
                event=EVENT_RUNOUT,
                kind=KIND_AUTOSWITCH,
            )
        )
        next_id += 1
    return runouts


async def apply_runout_zero_corrections(
    db: AsyncSession,
    printer_id: int,
    events: list,
    default_filament_cost: float,
) -> list[dict]:
    """Close every unambiguously-run-out spool at exactly label_weight.

    Runs AFTER all print rows so the arithmetic is one subtraction: ``tail =
    label_weight − weight_used``. A positive tail is drift the books never saw
    — it gets a ``runout`` history row (readers SUM the table, so the spool's
    history now adds up to the label). A negative tail means the books
    over-counted; per the AMS-sync rule a downward move is a correction, not a
    negative print: silent clamp, baseline pulled, low-stock re-armed, no row.

    Never fires for ``ambiguous``/``manual`` kinds (a tangled or preventively
    swapped spool is not empty) or for events whose slot/spool was not
    positively known.

    A pause-runout closes the books only when its episode was CLOSED by a
    spool_loaded — the same reel reinserted (AMS without backup, or a
    cut-filament test) keeps printing and is demonstrably not empty; topping
    it to the label invented 606 g on a half-full spool (X2D, 2026-08-24).
    An autoswitch is closed by definition: the firmware moved to the backup,
    the origin could not have continued. The negative clamp stays
    unconditional either way — books over the label are impossible
    arithmetic, not a claim about emptiness. With
    ``runout_archive_spool_enabled`` on, a closed episode also archives the
    spool — before the tail branch, whatever the tail's sign.
    """
    correction_layout = _printer_layout(None, printer_id)
    from backend.app.models.print_usage_event import (
        EVENT_RUNOUT,
        EVENT_SPOOL_LOADED,
        KIND_AMBIGUOUS,
        KIND_AUTOSWITCH,
        KIND_MANUAL,
    )

    events = without_stale_refill_runouts(events)
    runouts = [
        e
        for e in (events or [])
        if e.event == EVENT_RUNOUT
        and e.kind not in (KIND_AMBIGUOUS, KIND_MANUAL)
        and e.global_tray_id is not None
        and e.spool_id
    ]
    if not runouts:
        return []
    if not await _zero_point_enabled(db):
        return []
    archive_on_close = await _archive_on_runout_enabled(db)

    results: list[dict] = []
    touched = False
    archived_ids: list[int] = []
    for event in runouts:
        spool = (await db.execute(_spool_charge_stmt(event.spool_id))).scalar_one_or_none()
        if spool is None:
            continue
        loads_after = [
            e
            for e in (events or [])
            if e.event == EVENT_SPOOL_LOADED and e.global_tray_id == event.global_tray_id and e.id > event.id
        ]
        episode_closed = event.kind == KIND_AUTOSWITCH or bool(loads_after)
        # The reel is demonstrably empty only on a CLOSED episode — the same
        # test the positive tail uses below. Retiring it does not care which
        # way the tail went, nor whether a label lets the books close at all;
        # and it happens BEFORE the tail branch so ``_warn_if_low_stock`` (which
        # skips archived spools) stays quiet about a reel that is being retired.
        # Retiring asks one thing more than the books do: a load that froze the
        # SAME spool is that reel re-fed (the RFID path journals one when the
        # uuid was blank at runout), so only a different spool — or none yet
        # assigned — counts as the replacement.
        reel_replaced = event.kind == KIND_AUTOSWITCH or any(e.spool_id != event.spool_id for e in loads_after)
        if archive_on_close and reel_replaced and spool.archived_at is None:
            spool.archived_at = datetime.now(timezone.utc)
            archived_ids.append(spool.id)
            touched = True
            logger.info(
                "[UsageTracker] Runout zero-point: spool %d archived (empty reel, episode closed)",
                spool.id,
            )
        label = spool.label_weight or 0
        if label <= 0:
            continue
        tail = round(label - (spool.weight_used or 0), 1)
        if tail > 0 and not episode_closed:
            logger.info(
                "[UsageTracker] Runout on spool %d stays OPEN (no replacement seen) — not closing the books",
                spool.id,
            )
            continue
        if tail > 0:
            spool.weight_used = float(label)
            spool.last_used = datetime.now(timezone.utc)
            cost = None
            cost_per_kg = spool.cost_per_kg if spool.cost_per_kg is not None else default_filament_cost
            if cost_per_kg > 0:
                cost = round((tail / 1000.0) * cost_per_kg, 2)
            db.add(
                SpoolUsageHistory(
                    spool_id=spool.id,
                    printer_id=printer_id,
                    print_name=None,
                    weight_used=tail,
                    percent_used=int(round(tail / label * 100)),
                    status=RUNOUT_STATUS,
                    cost=cost,
                    archive_id=event.archive_id,
                )
            )
            await _warn_if_low_stock(db, spool, printer_id, event.global_tray_id)
            results.append(
                {
                    "spool_id": spool.id,
                    "weight_used": tail,
                    "percent_used": int(round(tail / label * 100)),
                    # The slot the event's tray is stored under (an AMS-HT is its own
                    # unit, not the external holder it used to be listed as).
                    "ams_id": correction_layout.slot_key(event.global_tray_id)[0],
                    "tray_id": correction_layout.slot_key(event.global_tray_id)[1],
                    "material": spool.material,
                    "cost": cost,
                    "slot_id": None,
                    "color": _spool_color_to_hex(spool.rgba),
                    "status": RUNOUT_STATUS,
                }
            )
            touched = True
            logger.info(
                "[UsageTracker] Runout zero-point: spool %d closed at label %dg (+%.1fg tail) on printer %d tray %d",
                spool.id,
                label,
                tail,
                printer_id,
                event.global_tray_id,
            )
        elif tail < 0:
            spool.weight_used = float(label)
            if (spool.weight_used_baseline or 0) > label:
                spool.weight_used_baseline = float(label)
            spool.low_stock_notified = False
            touched = True
            logger.info(
                "[UsageTracker] Runout zero-point: spool %d clamped down to label %dg (books had %.1fg over)",
                spool.id,
                label,
                -tail,
            )
    if touched:
        await db.commit()
    if archived_ids:
        # The runout row (when there is one) rides ``spool_usage_logged``; a
        # closed episode with a zero or negative tail produces no row at all,
        # so the Inventory page would never learn the reel is gone.
        from backend.app.core.websocket import ws_manager

        await ws_manager.broadcast({"type": "inventory_changed"})
    return results


def _spool_charge_stmt(spool_id: int):
    """The read every charge of a booking makes of the spool it is about to write.

    ``FOR UPDATE``: on PostgreSQL the row is held from here to the booking's commit, so a weight typed by
    hand meanwhile waits and then stands, as it does on SQLite, where the booking already owns the writer
    (``_lock_usage_archive``) before it reads any spool. Without it PostgreSQL wrote ``old + grams`` over
    the hand weight and left its lock flag standing over the wrong figure; and a spool deleted between the
    read and the commit took the whole print's booking down with it. SQLite's dialect emits no
    ``FOR UPDATE``: nothing changes there. ``populate_existing`` so the row read after a wait is the row
    as committed, never a copy this session loaded earlier.

    Not upstream's ``weight_used = weight_used + grams`` (5b34997df): that books the print on top of a
    weight weighed AFTER it. Lock order: the archive first (the callers hold it), then spools.
    """
    return select(Spool).where(Spool.id == spool_id).with_for_update().execution_options(populate_existing=True)


async def record_ams_sync_usage(
    db: AsyncSession,
    spool: Spool,
    *,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    new_used: float,
) -> float:
    """Move a spool's ``weight_used`` to the AMS reading, and leave a row behind.

    Both AMS-sync sites — the live one in ``main.on_ams_change`` and the manual
    ``POST /inventory/sync-ams-weights`` — go through here, so the rule cannot
    drift between them the way the grams conversion once did.

    ⚠️ **This is the one write path that used to move the books in silence.**
    Every other writer of ``weight_used`` (the 3MF path, the layer path, the
    remain%-delta fallback) adds a ``SpoolUsageHistory`` row beside the number,
    which is why a discrepancy between them is meaningful at all — and why an
    AMS sync that skipped the row was invisible until someone summed the history
    by hand and found 154 g of prints against a spool the page called spent.

    An **increase** is genuine consumption this instance did not witness — a job
    started from the touchscreen, a purge, a spool moved between printers — so it
    earns a row and feeds the forecast like any other. A **decrease** is a
    correction of our own books, not a negative print, and gets no row: every
    reader of this table SUMs it, and a negative row would quietly subtract from
    farm-wide consumption. It re-arms the low-stock warning instead, because a
    spool that was topped up and then burnt back down in one print would
    otherwise stay silent (m117).

    Returns the delta in grams — positive when filament went missing.
    """
    old_used = float(spool.weight_used or 0.0)
    delta = round(new_used - old_used, 1)
    spool.weight_used = new_used

    if delta <= 0:
        if (spool.weight_used_baseline or 0) > new_used:
            spool.weight_used_baseline = new_used
        spool.low_stock_notified = False
        return delta

    label = spool.label_weight or 0
    spool.last_used = datetime.now(timezone.utc)
    db.add(
        SpoolUsageHistory(
            spool_id=spool.id,
            printer_id=printer_id,
            print_name=None,
            weight_used=delta,
            percent_used=int(round(delta / label * 100)) if label > 0 else 0,
            status=AMS_SYNC_STATUS,
            cost=None,
            archive_id=None,
        )
    )
    await _warn_if_low_stock(db, spool, printer_id, _global_tray_id(ams_id, tray_id))
    logger.info(
        "[UsageTracker] Spool %d reconciled +%.1fg from AMS reading on printer %d AMS%d-T%d (%s -> %s)",
        spool.id,
        delta,
        printer_id,
        ams_id,
        tray_id,
        round(old_used, 1),
        new_used,
    )
    return delta


async def sync_spool_weight_from_ams(
    db: AsyncSession,
    spool: Spool,
    *,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    new_used: float,
) -> float:
    """Write an AMS reading through ``record_ams_sync_usage`` -- unless the spool changed since the caller
    compared it. The one door of both AMS-sync sites (``main.on_ams_change`` and the Sync button).

    The caller decided on a copy of the spool it loaded earlier. Under the row's write hold the two columns
    are read again: a weight entered by hand since then (which also locks the spool), or any other write,
    means that decision is stale -- nothing is written, the copy is refreshed, and the next reading decides
    on what is stored now. Without this the AMS figure overwrote the hand weight and its lock flag stayed
    set over it (upstream 5b34997df, WL-6).

    Returns the delta in grams, ``0.0`` when nothing was written.
    """
    from backend.app.core.database import take_write_lock

    compared = float(spool.weight_used or 0.0)
    with db.no_autoflush:
        await take_write_lock(db, Spool.__table__, spool.id)
        stored = (
            await db.execute(
                select(Spool.weight_used, Spool.weight_locked).where(Spool.id == spool.id).with_for_update()
            )
        ).first()
    if stored is None:
        return 0.0
    if stored.weight_locked or abs(float(stored.weight_used or 0.0) - compared) > 1e-6:
        logger.info(
            "[UsageTracker] Spool %d changed since its AMS reading was compared (stored %s, locked=%s) — not synced",
            spool.id,
            stored.weight_used,
            bool(stored.weight_locked),
        )
        await db.refresh(spool)
        return 0.0
    return await record_ams_sync_usage(
        db, spool, printer_id=printer_id, ams_id=ams_id, tray_id=tray_id, new_used=new_used
    )


async def _resolve_spool_id_for_tray(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    db: AsyncSession,
    spool_assignments_snapshot: dict[tuple[int, int], int] | None = None,
    print_started_at: datetime | None = None,
) -> int | None:
    """Resolve spool ID for a tray with safe support for mid-print reassignment.

    Resolution order:
    1. If snapshot exists and live assignment changed *during this print*, use live spool.
    2. Otherwise use snapshot spool when available.
    3. Fall back to live assignment.
    """
    key = (ams_id, tray_id)
    snapshot_spool_id = spool_assignments_snapshot.get(key) if spool_assignments_snapshot else None

    # Backward-compatible fast path: if we have a snapshot but no print-start
    # timestamp, preserve legacy behavior and avoid extra DB lookups.
    if snapshot_spool_id is not None and print_started_at is None:
        return snapshot_spool_id

    result = await db.execute(
        select(SpoolAssignment).where(
            SpoolAssignment.printer_id == printer_id,
            SpoolAssignment.ams_id == ams_id,
            SpoolAssignment.tray_id == tray_id,
        )
    )
    live_assignment = result.scalar_one_or_none()

    if snapshot_spool_id is not None:
        if live_assignment and live_assignment.spool_id != snapshot_spool_id:
            live_created_ts = _to_epoch_seconds(getattr(live_assignment, "created_at", None))
            started_ts = _to_epoch_seconds(print_started_at)
            if live_created_ts is not None and started_ts is not None and live_created_ts >= started_ts:
                logger.info(
                    "[UsageTracker] Assignment changed during print for printer %d AMS%d-T%d: snapshot spool %d -> live spool %d",
                    printer_id,
                    ams_id,
                    tray_id,
                    snapshot_spool_id,
                    live_assignment.spool_id,
                )
                return live_assignment.spool_id
        return snapshot_spool_id

    if live_assignment:
        return live_assignment.spool_id

    return None


def _machine_tray_lookup(printer_manager, printer_id: int) -> dict | None:
    """The machine's current global-tray map (AMS + externals), or None when
    no state is available. Used to reverse BS's send-side mapping remaps."""
    state = printer_manager.get_status(printer_id)
    raw = getattr(state, "raw_data", None) if state else None
    if not raw:
        return None
    from backend.app.services.spoolman_tracking import build_ams_tray_lookup

    return build_ams_tray_lookup(raw)


async def on_print_start(
    printer_id: int,
    data: dict,
    printer_manager,
    db: AsyncSession | None = None,
    spoolman_owns_usage: bool = False,
    archive_identity: str | None = None,
    start_seen: bool = False,
) -> datetime | None:
    """Capture AMS tray remain% and spool assignments at print start.

    Returns the new session's ``started_at`` -- the key ``claim_session`` stamps it by once the start's
    archive is decided -- or None when no session was made. ``archive_identity`` stamps it at creation, for
    a caller that already holds the archive (an adoption).

    The capture runs for **both** inventory backends. The persisted row carries
    the tray-change log, which is the only record of which spool fed which
    layers when AMS filament backup swaps trays, and Spoolman's own durable row
    (#1820) does not hold it — capturing on one side only would leave Spoolman
    users with the mid-print-restart attribution bug this fixes for everyone
    else.

    ``spoolman_owns_usage`` keeps the in-memory session out of
    ``_active_sessions``. That dict doubles as ``on_ams_change``'s "a print is
    running, so skip the remain%-based weight sync because the internal tracker
    will deduct precisely" flag; registering a session the internal tracker will
    never complete would suppress a sync those users still need.

    ``start_seen`` is the start boundary's own answer (``PrintObservation.start_seen``, G03 §H0), stored on
    the start tray snapshot (§H8); an adoption passes False. The live layer is never read for it: several
    awaits lie between the frame and this handler.
    """
    # A new print is a new question: no completion mark of an earlier print outlives this start.
    _completing.pop(printer_id, None)

    state = printer_manager.get_status(printer_id)
    if not state or not state.raw_data:
        logger.debug("[UsageTracker] No state for printer %d, skipping", printer_id)
        return None

    ams_raw = state.raw_data.get("ams", [])
    ams_data = ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw if isinstance(ams_raw, list) else []
    # An AMS-less machine (mini + external holder) has no remains to snapshot
    # — but it still needs everything else this function does: the session
    # carries the dispatched mapping, seeds the journal start row and anchors
    # the runout machinery. The old "no AMS -> skip" gate silently killed all
    # of that (2026-08-24: four minis printed with no start events at all).

    from backend.app.services.slot_filament_weight import weight_pending

    tray_remain_start: dict[tuple[int, int], int] = {}
    tray_uuid_start: dict[tuple[int, int], str] = {}
    for ams_unit in ams_data:
        ams_id = int(ams_unit.get("id", 0))
        for tray in ams_unit.get("tray", []):
            tray_id = int(tray.get("id", 0))
            remain = usable_remain_percent(tray.get("remain"))
            # A tray whose weight is still to go, or has not shown yet, reports no start figure (G03 §W5).
            if remain is not None and not weight_pending(printer_id, ams_id, tray_id, tray):
                tray_remain_start[(ams_id, tray_id)] = remain
                uuid = str(tray.get("tray_uuid", "") or "")
                if uuid and set(uuid) != {"0"}:
                    tray_uuid_start[(ams_id, tray_id)] = uuid

    print_name = data.get("subtask_name", "") or data.get("filename", "unknown")

    # Capture tray_now at print start (reliable, unlike at completion where it's 255)
    tray_now_at_start = state.tray_now if state else -1
    # What stood in each tray, at the same moment and before any await (G03 §H8).
    tray_snapshot_start = _capture_start_snapshot(printer_id, state, printer_manager, start_seen)

    # --- Diagnostic logging: dump mapping-related MQTT fields at print start ---
    # This helps us understand what each printer model reports for slot-to-tray mapping.
    mapping_field = state.raw_data.get("mapping")
    logger.info(
        "[UsageTracker] PRINT START printer %d: mapping=%s, tray_now=%d, last_loaded_tray=%s",
        printer_id,
        mapping_field,
        tray_now_at_start,
        getattr(state, "last_loaded_tray", "N/A"),
    )
    # Log all raw_data keys containing "map" or "ams" for discovery
    map_keys = {k: state.raw_data[k] for k in state.raw_data if "map" in k.lower()}
    if map_keys:
        logger.info("[UsageTracker] PRINT START printer %d: mapping-related keys: %s", printer_id, map_keys)
    # Log per-tray summary: tray_now, tray_tar, tray_type, tray_color for each slot
    for ams_unit in ams_data:
        ams_id = int(ams_unit.get("id", 0))
        tray_summary = []
        for tray in ams_unit.get("tray", []):
            tray_summary.append(
                f"T{tray.get('id', '?')}(type={tray.get('tray_type', '')}, "
                f"color={tray.get('tray_color', '')}, "
                f"now={ams_raw.get('tray_now', '?') if isinstance(ams_raw, dict) else '?'}, "
                f"tar={ams_raw.get('tray_tar', '?') if isinstance(ams_raw, dict) else '?'})"
            )
        logger.info("[UsageTracker] PRINT START printer %d AMS %d: %s", printer_id, ams_id, ", ".join(tray_summary))

    # Snapshot spool assignments so usage isn't lost if on_ams_change unlinks mid-print
    spool_assignments: dict[tuple[int, int], int] = {}
    if db:
        assign_result = await db.execute(select(SpoolAssignment).where(SpoolAssignment.printer_id == printer_id))
        for assignment in assign_result.scalars().all():
            spool_assignments[(assignment.ams_id, assignment.tray_id)] = assignment.spool_id
        if spool_assignments:
            logger.info(
                "[UsageTracker] Snapshotted %d spool assignments for printer %d: %s",
                len(spool_assignments),
                printer_id,
                {f"{k[0]}-{k[1]}": v for k, v in spool_assignments.items()},
            )

    # Always create session (even without valid remain data) so print_name
    # is available at completion for 3MF-based tracking
    session = PrintSession(
        printer_id=printer_id,
        print_name=print_name,
        started_at=datetime.now(timezone.utc),
        tray_remain_start=tray_remain_start,
        tray_uuid_start=tray_uuid_start,
        tray_now_at_start=tray_now_at_start,
        spool_assignments=spool_assignments,
        ams_mapping=data.get("ams_mapping"),
        archive_identity=archive_identity,
        owner_tracked=True,
        tray_snapshot_start=tray_snapshot_start,
    )
    if spoolman_owns_usage:
        _active_sessions.pop(printer_id, None)
    else:
        _active_sessions[printer_id] = session

    # Mirror to the DB so a restart mid-print doesn't lose the context. The
    # tray log itself lives in ``print_usage_events`` since m153 — the session
    # row keeps only context, and its legacy ``tray_change_log`` column is
    # cleared here so a stale value can never shadow the journal. The seed
    # tray (bambu_mqtt cleared + reseeded the state log before this callback)
    # becomes the journal's EVENT_START row.
    if db:
        try:
            await persist_session(db, session)
            # The journal's opening row may name a Spoolman spool: a first fact (C047 S41).
            from backend.app.services import spoolman_activity

            async with spoolman_activity.first_evidence("usage_journal"):
                await _journal_print_start(db, printer_id, state)
        except Exception:
            logger.exception("[UsageTracker] Failed to persist print session for printer %d", printer_id)

    if tray_remain_start:
        logger.info(
            "[UsageTracker] Captured start remain%% for printer %d (%d trays): %s",
            printer_id,
            len(tray_remain_start),
            {f"{k[0]}-{k[1]}": v for k, v in tray_remain_start.items()},
        )
    else:
        logger.debug("[UsageTracker] No valid remain%% for printer %d, 3MF fallback available", printer_id)
    return session.started_at


class _UsageArchiveChanged(RuntimeError):
    pass


async def _lock_usage_archive(db, archive_id, identity):
    from backend.app.core.database import take_write_lock
    from backend.app.models.archive import PrintArchive
    from backend.app.services.print_execution import NONCURRENT

    with db.no_autoflush:
        await take_write_lock(db, PrintArchive.__table__, archive_id)
        archive = (
            await db.execute(
                select(PrintArchive.recovery_identity, PrintArchive.extra_data)
                .where(PrintArchive.id == archive_id)
                .with_for_update()
            )
        ).first()
    if archive is None or archive.recovery_identity != identity or NONCURRENT in (archive.extra_data or {}):
        raise _UsageArchiveChanged()
    return archive


async def on_print_complete(*args, **kwargs) -> list[dict]:
    # The session leaves memory at the top of the booking and the commit comes after the file analysis;
    # the mark holds the remain% weight sync off across that gap for every caller (the reconcile has no
    # completion callback around it) and ends with the booking, the rollback below included.
    printer_id = kwargs.get("printer_id") if "printer_id" in kwargs else args[0]
    with completion_in_progress(printer_id):
        try:
            return await _on_print_complete(*args, **kwargs)
        except _UsageArchiveChanged:
            # No spool/history mutation is allowed to escape onto a reused id.
            db = kwargs.get("db") or args[3]
            await db.rollback()
            return []


async def _on_print_complete(
    printer_id: int,
    data: dict,
    printer_manager,
    db: AsyncSession,
    archive_id: int | None = None,
    ams_mapping: list[int] | None = None,
    expected_print_name: str | None = None,
    file_analysis=None,
    analysis_attempted: bool = False,
    archive_snapshot=None,
    expected_identity: str | None = None,
    expected_epoch: int | None = None,
    owner_only: bool = False,
    infer_unobserved_runouts: bool = False,
) -> list[dict]:
    """Compute consumption deltas and update spool weight_used/last_used.

    ``owner_only`` is for a caller that did not watch the print end (the reconcile): a session is lent only
    if it belongs to the closing archive, by ``session_belongs_to`` -- whether or not that archive has a name
    (Codex USO-2). ``expected_print_name`` is only the exact-name fallback for a pre-m221 row.

    ``infer_unobserved_runouts`` is the reconcile's too: a reel the printer proves ran dry while nobody
    watched closes at its label (``unobserved_autoswitch_runouts``); nothing else of the booking changes.

    Uses two tracking strategies in priority order:
    1. 3MF per-filament estimates (primary) - precise slicer data for all spools
    2. AMS remain% delta (fallback) - only for trays not already handled by 3MF

    Returns a list of dicts describing what was logged (for WebSocket broadcast).
    """
    from sqlalchemy import select

    from backend.app.api.routes.settings import get_setting
    from backend.app.models.spool_usage_history import SpoolUsageHistory
    from backend.app.services import queue_sources

    if expected_epoch is not None and queue_sources.current_epoch() != expected_epoch:
        return []

    snapshot = None
    if archive_id:
        from backend.app.models.archive import PrintArchive
        from backend.app.services.print_execution import NONCURRENT

        snapshot = archive_snapshot or await db.get(PrintArchive, archive_id, populate_existing=True)
        if snapshot is None or NONCURRENT in (snapshot.extra_data or {}):
            return []
        if expected_identity is not None and snapshot.recovery_identity != expected_identity:
            return []
        expected_identity = snapshot.recovery_identity

    session = _active_sessions.pop(printer_id, None)
    from_row = False
    if session is None:
        # Restart mid-print: the in-memory session is gone but the print-start
        # row survived. Without this the completion path loses the dispatched
        # mapping and the assignment snapshot, and attributes the whole print to
        # whichever tray happened to finish it.
        try:
            await restore_session(db, printer_id)
        except Exception:
            logger.exception("[UsageTracker] Failed to restore print session for printer %d", printer_id)
        session = _active_sessions.pop(printer_id, None)
        from_row = session is not None

    # Reconcile-driven completions name the print they are closing. A session
    # that belongs to a DIFFERENT print (the printer moved on during an
    # unsupervised gap) must not lend its mapping — put it back untouched and
    # book from the 3MF estimate alone. Belonging is the session's archive
    # stamp, never a name the printer may have renamed (GH #115). A session
    # stamped with another archive is never lent, by any caller, whatever the
    # closing archive is called (Codex USO-2); a caller that did not watch the
    # print end (``owner_only``) also refuses an unclaimed start, and only a
    # pre-m221 session keeps the exact-name rule.
    closing_identity = snapshot.recovery_identity if snapshot is not None else None
    if session is None:
        refuse = False
    elif owner_only or expected_print_name:
        refuse = not session_belongs_to(
            session, archive_identity=closing_identity, archive_print_name=expected_print_name
        )
    else:
        refuse = (
            session.archive_identity is not None
            and closing_identity is not None
            and session.archive_identity != closing_identity
        )
    if refuse:
        # "Back" is where it was: a session read from the row was never in memory -- a Spoolman print's
        # never is -- and registering it would switch off that print's remain% sync (Codex USO-3).
        if not from_row:
            _active_sessions[printer_id] = session
        session = None

    # The caller's mapping comes from the MQTT request-topic capture and the
    # in-memory ``_print_ams_mappings`` dict, both of which a restart destroys.
    if not ams_mapping and session and session.ams_mapping:
        ams_mapping = session.ams_mapping

    status = data.get("status", "completed")
    results = []
    handled_trays: set[tuple[int, int]] = set()

    # Fetch default filament cost from settings for fallback
    default_cost_str = await get_setting(db, "default_filament_cost")
    default_filament_cost = float(default_cost_str) if default_cost_str else 0.0

    # Optional emergency-swap purge (grams per autoswitch runout, default 0).
    _purge_str = await get_setting(db, "runout_purge_grams")
    try:
        runout_purge_grams = float(_purge_str) if _purge_str else 0.0
    except ValueError:
        runout_purge_grams = 0.0

    logger.info(
        "[UsageTracker] on_print_complete: printer=%d, archive=%s, session=%s, ams_mapping=%s",
        printer_id,
        archive_id,
        "yes" if session else "no",
        ams_mapping,
    )

    # --- Diagnostic logging: dump mapping-related MQTT fields at print completion ---
    state = printer_manager.get_status(printer_id)
    if state and state.raw_data:
        logger.info(
            "[UsageTracker] PRINT COMPLETE printer %d: mapping=%s, tray_now=%s, last_loaded_tray=%s",
            printer_id,
            state.raw_data.get("mapping"),
            state.tray_now,
            getattr(state, "last_loaded_tray", "N/A"),
        )

    # The print's journal (m153): runout/spool-change boundaries with spool
    # ids frozen at event time. With events present, the assignment snapshot
    # wins unconditionally over a live reassignment — the journal owns
    # mid-print changes, so "live wins" keeps only its wrong-assignment-
    # correction case on journal-less prints (print_started_at=None routes
    # _resolve_spool_id_for_tray onto its snapshot fast path).
    journal_events: list = []
    journal_loaded = False
    if archive_id:
        try:
            from backend.app.services.print_usage_journal import load_events

            journal_events = without_stale_refill_runouts(await load_events(db, printer_id, archive_id))
            journal_loaded = True
        except Exception:
            logger.exception("[UsageTracker] Journal load failed for archive %s", archive_id)
    # Read now, from the printer as the reconcile found it; only the zero-point below consumes it.
    # A journal that failed to load proves no absence of a runout.
    unobserved_trays: list[tuple[int, int]] = []
    if infer_unobserved_runouts and journal_loaded and status == "completed":
        unobserved_trays = unobserved_autoswitch_trays(
            journal_events=journal_events,
            dispatched_mapping=ams_mapping,
            raw_data=state.raw_data if state else None,
            layout=_printer_layout(printer_manager, printer_id),
        )
    # "Live assignment wins" is suspended only when the journal holds
    # BOUNDARY events (runout / spool_loaded / a runout tail) — those own mid-print changes.
    # Any print has a start row (and jams leave pause rows), so keying on
    # "any journal row" would kill the legitimate wrong-link correction for
    # every print; a jam-time spool swap stays on the old live-wins semantics.
    from backend.app.models.print_usage_event import (
        EVENT_FEED_RETURN as _EV_RETURN,
        EVENT_RUNOUT as _EV_RUNOUT,
        EVENT_SPOOL_LOADED as _EV_LOADED,
        EVENT_TAIL_START as _EV_TAIL,
    )

    has_boundary_events = any(e.event in (_EV_RUNOUT, _EV_LOADED, _EV_TAIL, _EV_RETURN) for e in journal_events)
    effective_started_at = None if has_boundary_events else (session.started_at if session else None)

    # Filament the trackers read and could not charge to any spool (audit D4).
    uncharged: list[tuple[int, float]] = []

    # --- Path 1 (PRIMARY): 3MF per-filament estimates ---
    if archive_id:
        print_name = (
            (session.print_name if session else None) or data.get("subtask_name", "") or data.get("filename", "unknown")
        )
        # Everything above is a read/snapshot. The analysis worker may take
        # seconds, therefore the completion transaction starts only after it.
        await db.commit()
        threemf_results = await _track_from_3mf(
            printer_id,
            archive_id,
            status,
            print_name,
            handled_trays,
            printer_manager,
            db,
            ams_mapping=ams_mapping,
            tray_now_at_start=session.tray_now_at_start if session else -1,
            last_progress=data.get("last_progress", 0.0),
            last_layer_num=data.get("last_layer_num", 0),
            completion=CompletionSnapshot.from_event(data),
            default_filament_cost=default_filament_cost,
            spool_assignments=session.spool_assignments if session else None,
            print_started_at=effective_started_at,
            journal_events=journal_events,
            runout_purge_grams=runout_purge_grams,
            file_analysis=file_analysis,
            analysis_attempted=analysis_attempted,
            archive_snapshot=archive_snapshot,
            uncharged=uncharged,
            expected_identity=expected_identity,
            start_snapshot=session.tray_snapshot_start if session else None,
            owner_only=owner_only,
        )
        results.extend(threemf_results)

    if expected_epoch is not None and queue_sources.current_epoch() != expected_epoch:
        raise _UsageArchiveChanged()
    if archive_id:
        await _lock_usage_archive(db, archive_id, expected_identity)

    # Belt-and-braces against the multicolour runout double-count: every tray
    # the journal names is off-limits to the remain%-delta fallback, whether
    # or not Path 1 managed to attribute it.
    completion_layout = _printer_layout(printer_manager, printer_id)
    for tray in journal_touched_trays(journal_events):
        handled_trays.add(completion_layout.slot_key(tray))

    # The slots the print was dispatched to use — only these are worth a word
    # when they cannot be charged. Empty when the mapping is unknown.
    print_used_keys = {completion_layout.slot_key(t) for t in (ams_mapping or []) if isinstance(t, int) and t >= 0}

    # --- Path 2 (FALLBACK): AMS remain% delta (only for trays not handled by 3MF) ---
    # Entered even when no slot had a reading at print start, so a used slot
    # that cannot be charged is still named below instead of skipped unseen.
    if session:
        state = printer_manager.get_status(printer_id)
        if state and state.raw_data:
            ams_raw = state.raw_data.get("ams", [])
            ams_data = (
                ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw if isinstance(ams_raw, list) else []
            )

            for ams_unit in ams_data:
                ams_id = int(ams_unit.get("id", 0))
                for tray in ams_unit.get("tray", []):
                    tray_id = int(tray.get("id", 0))
                    key = (ams_id, tray_id)

                    if key in handled_trays:
                        continue  # Already tracked via 3MF

                    if key not in session.tray_remain_start:
                        # No usable remain% when the print began, so no delta to
                        # charge. Said out loud (upstream #2843) for the same
                        # reason as the skips below: a slot the print used went
                        # missing from the accounting without a word. Common on
                        # spools without RFID, which report remain = -1 until a
                        # remaining amount is set by hand.
                        if not print_used_keys or key in print_used_keys:
                            logger.info(
                                "[UsageTracker] AMS%d-T%d: no valid remain%% at print start, nothing to charge "
                                "for printer %d",
                                ams_id,
                                tray_id,
                                printer_id,
                            )
                        continue

                    # ⚠️ A zero here is refused, not read as "empty" — see
                    # ``usable_remain_percent``. Taking it at face value charged
                    # ``start - 0``: up to the whole reel, on the sentinel the
                    # firmware emits whenever it has nothing to report.
                    current_remain = usable_remain_percent(tray.get("remain"))
                    if current_remain is None:
                        continue

                    # Spool swap mid-print — the RFID uuid changed, so this is
                    # a different physical reel and the delta belongs to nobody
                    # we can name (parity with the Spoolman remain-delta gate).
                    start_uuid = session.tray_uuid_start.get(key, "")
                    cur_uuid = str(tray.get("tray_uuid", "") or "")
                    if start_uuid and cur_uuid and set(cur_uuid) != {"0"} and start_uuid != cur_uuid:
                        logger.info(
                            "[UsageTracker] AMS%d-T%d: spool swapped mid-print (uuid changed), skipping remain-delta",
                            ams_id,
                            tray_id,
                        )
                        continue

                    start_remain = session.tray_remain_start[key]
                    delta_pct = start_remain - current_remain

                    if delta_pct <= 0:
                        continue  # No consumption or tray was refilled

                    spool_id = await _resolve_spool_id_for_tray(
                        printer_id=printer_id,
                        ams_id=ams_id,
                        tray_id=tray_id,
                        db=db,
                        spool_assignments_snapshot=session.spool_assignments,
                        print_started_at=effective_started_at,
                    )
                    if spool_id is None:
                        continue

                    # Load spool
                    spool_result = await db.execute(_spool_charge_stmt(spool_id))
                    spool = spool_result.scalar_one_or_none()
                    if not spool:
                        continue

                    # Compute weight consumed
                    weight_grams = (delta_pct / 100.0) * spool.label_weight

                    # Update spool
                    spool.weight_used = (spool.weight_used or 0) + weight_grams
                    spool.last_used = datetime.now(timezone.utc)
                    await _warn_if_low_stock(db, spool, printer_id, _global_tray_id(ams_id, tray_id))

                    # Calculate cost for this usage
                    cost = None
                    cost_per_kg = spool.cost_per_kg if spool.cost_per_kg is not None else default_filament_cost
                    if cost_per_kg > 0:
                        cost = round((weight_grams / 1000.0) * cost_per_kg, 2)

                    # Insert usage history record
                    history = SpoolUsageHistory(
                        spool_id=spool.id,
                        printer_id=printer_id,
                        print_name=session.print_name,
                        weight_used=round(weight_grams, 1),
                        percent_used=delta_pct,
                        status=status,
                        cost=cost,
                        archive_id=archive_id,
                    )
                    db.add(history)

                    handled_trays.add(key)
                    results.append(
                        {
                            "spool_id": spool.id,
                            "weight_used": round(weight_grams, 1),
                            "percent_used": delta_pct,
                            "ams_id": ams_id,
                            "tray_id": tray_id,
                            "material": spool.material,
                            "cost": cost,
                            # AMS remain%-delta fallback has no 3MF slot — slot_id
                            # stays None so it is excluded from the colour rewrite.
                            "slot_id": None,
                            "color": _spool_color_to_hex(spool.rgba),
                        }
                    )

                    logger.info(
                        "[UsageTracker] Spool %d consumed %.1fg (%d%%) on printer %d AMS%d-T%d (AMS fallback, %s)",
                        spool.id,
                        weight_grams,
                        delta_pct,
                        printer_id,
                        ams_id,
                        tray_id,
                        status,
                    )

    if results:
        await db.commit()

    # --- Update PrintArchive.cost from THIS print session only ---
    #
    # Cover any filament weight that wasn't tracked by an inventory spool with
    # the global default rate (#1344). Without this, a multi-color print where
    # only some AMS trays are mapped to inventory spools would record only the
    # mapped slots' share — e.g. $0.01 for a 110 g print when 3 of 4 trays had
    # no spool record. archive.py sets a correct whole-print cost initially
    # (total grams × primary cost_per_kg), but this block overwrites it, so the
    # overwrite must reconstruct the whole-print cost.

    if archive_id and results:
        from sqlalchemy import select

        from backend.app.models.archive import PrintArchive

        archive_result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
        archive = archive_result.scalar_one_or_none()
        if archive:
            await _lock_usage_archive(db, archive_id, expected_identity)
            total_cost = sum(r.get("cost", 0) or 0 for r in results)
            tracked_grams = sum(r.get("weight_used", 0) or 0 for r in results)
            # Effective weight = the print's own (see actual_filament_grams): the
            # estimate of a completed print, a stopped one's weight up to where it
            # stopped. The filament no inventory spool was charged for (#1344) is
            # costed at the default rate, completed or not.
            effective_grams = actual_filament_grams(
                tracked_grams, archive.filament_used_grams, stopped_progress=archive.stopped_progress
            )
            untracked_grams = max(0.0, effective_grams - tracked_grams)
            if untracked_grams > 0 and default_filament_cost > 0:
                total_cost += (untracked_grams / 1000.0) * default_filament_cost
            if total_cost > 0:
                archive.cost = round(total_cost, 2)
            if effective_grams != (archive.filament_used_grams or 0):
                archive.filament_used_grams = effective_grams
            await db.commit()

    # --- Runout zero corrections, AFTER every print row and the archive cost ---
    # The tail is lifetime drift, not this print's consumption: it must not
    # inflate the archive's cost/weight above, but it is broadcast so the UI
    # sees the spool close out.
    try:
        if archive_id:
            await _lock_usage_archive(db, archive_id, expected_identity)
        unobserved_runouts = (
            unobserved_autoswitch_runouts(
                printer_id=printer_id,
                archive_id=archive_id,
                trays=unobserved_trays,
                journal_events=journal_events,
                charged=results,
                layout=_printer_layout(printer_manager, printer_id),
                spool_assignments=session.spool_assignments if session else None,
            )
            if unobserved_trays
            else []
        )
        correction_results = await apply_runout_zero_corrections(
            db, printer_id, journal_events + unobserved_runouts, default_filament_cost
        )
        results.extend(correction_results)
    except _UsageArchiveChanged:
        raise
    except Exception:
        logger.exception("[UsageTracker] Runout zero corrections failed for printer %d", printer_id)

    # One word for the whole print, after every write of the completion — on the
    # caller's session, as upstream: opening a second one inside the completion
    # transaction would wait on its own write lock on SQLite.
    if uncharged:
        from backend.app.services import spool_assignment_notifications

        await spool_assignment_notifications.notify_usage_not_recorded(printer_id, uncharged, db, logger)

    return results


def _global_tray_key(tray: int, layout: TrayLayout | None = None) -> tuple[int, int]:
    """``(ams_id, tray_id)`` of a global tray id — the key ``handled_trays`` holds (``utils/tray_ids.slot_key``)."""
    return slot_key(tray, layout)


def _every_ams_tray_key(state) -> set[tuple[int, int]]:
    """Every ``(ams_id, tray_id)`` of the AMS units the printer reports — what the remain-delta
    fallback walks."""
    raw = getattr(state, "raw_data", None) or {}
    ams_raw = raw.get("ams", [])
    units = ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw if isinstance(ams_raw, list) else []
    keys: set[tuple[int, int]] = set()
    for unit in units:
        if not isinstance(unit, dict):
            continue
        for tray in unit.get("tray", []) or []:
            if isinstance(tray, dict):
                try:
                    keys.add((int(unit.get("id", 0)), int(tray.get("id", 0))))
                except (TypeError, ValueError):
                    continue
    return keys


def _log_slot_plan(prefix: str, archive_id, plan) -> None:
    """One line for what a multi-filament print's slot plan decided (G03 §H2): the slots split by
    their own chronology, those a backup fed from the start, and each refusal with its reason."""
    if plan.changes or plan.sole:
        logger.info(
            "%s 3MF: archive %s slot chronologies %s, fed from the start by a backup %s",
            prefix,
            archive_id,
            plan.changes,
            plan.sole,
        )
    for slot, reason in sorted(plan.refused.items()):
        logger.info("%s 3MF: archive %s slot %d keeps its mapping and journal: %s", prefix, archive_id, slot, reason)


# The mapping sources of the print's start (G03 §H0); ``mqtt`` and ``color_match`` are read late.
_START_MAPPING_SOURCES = frozenset({"print_cmd", "queue", "print_cmd+queue_external"})


def emptied_start_backup_of(
    raw_tray_log: list,
    fed_slot: dict,
    slot_to_tray,
    *,
    start_mapping: bool,
    start_snapshot,
    journal_events,
    reels=None,
) -> int | None:
    """``usage_attribution.emptied_start_backup`` (G03 §H5) as both writers ask it."""
    from backend.app.utils.usage_attribution import emptied_start_backup

    index = int(fed_slot.get("slot_id") or 0) - 1
    trays = list(slot_to_tray or [])
    mapped = trays[index] if 0 <= index < len(trays) else None
    answered = (
        isinstance(mapped, int) and mapped >= 0 and bool(journal_boundaries_for_tray(journal_events or [], mapped))
    )
    return emptied_start_backup(
        raw_tray_log,
        fed_slot=fed_slot,
        slot_to_tray=slot_to_tray,
        start_mapping=start_mapping,
        snapshot=start_snapshot,
        journal_events=journal_events,
        journal_answered=answered,
        reels=reels,
    )


async def journal_reels(db: AsyncSession, journal_events: list | None) -> dict:
    """The inventory reels the journal froze for each tray, as filaments (G03 §H0's third tier)."""
    from backend.app.utils.usage_attribution import filament_of_reel, frozen_reels

    ids = frozen_reels(journal_events, spoolman=False)
    if not ids:
        return {}
    rows = {
        spool.id: spool for spool in (await db.execute(select(Spool).where(Spool.id.in_(set(ids.values()))))).scalars()
    }
    return {
        tray: filament_of_reel(
            idx=rows[spool_id].slicer_filament,
            material=rows[spool_id].material,
            rgba=rows[spool_id].rgba,
            extra_colors=rows[spool_id].extra_colors,
        )
        for tray, spool_id in ids.items()
        if spool_id in rows
    }


def _closing_print_memory(printer_id: int, archive_id: int, state, *, owner_only: bool):
    """``(tray chronology memory, live raw state)`` of the print being booked (G03 §H6).

    The live end watched its print end: the client's memory is that print's. A caller that did not
    (the reconcile, ``owner_only``) takes them only while the client's journal generation is the one
    the run lifecycle bound to this archive — otherwise the memory is a restart's empty list or the
    next print's, so the journal is the chronology (memory None) and no live state is this print's.
    """
    if state is None:
        return None, None
    if owner_only:
        from backend.app.services.print_usage_journal import tail_bound_to

        if not tail_bound_to(printer_id, archive_id):
            return None, None
    return list(getattr(state, "tray_change_log", []) or []), getattr(state, "raw_data", None)


async def _track_from_3mf(
    printer_id: int,
    archive_id: int,
    status: str,
    print_name: str,
    handled_trays: set[tuple[int, int]],
    printer_manager,
    db: AsyncSession,
    ams_mapping: list[int] | None = None,
    tray_now_at_start: int = -1,
    last_progress: float = 0.0,
    last_layer_num: int = 0,
    default_filament_cost: float = 0.0,
    spool_assignments: dict[tuple[int, int], int] | None = None,
    print_started_at: datetime | None = None,
    journal_events: list | None = None,
    runout_purge_grams: float = 0.0,
    file_analysis=None,
    analysis_attempted: bool = False,
    archive_snapshot=None,
    uncharged: list[tuple[int, float]] | None = None,
    completion: CompletionSnapshot | None = None,
    expected_identity: str | None = None,
    start_snapshot: dict | None = None,
    owner_only: bool = False,
) -> list[dict]:
    """Track usage from 3MF per-filament slicer data (primary path).

    Uses slicer-estimated filament weight for all spools (BL and non-BL).
    For partial prints (failed/aborted), tries per-layer gcode data first,
    then falls back to linear scaling by progress.

    How far the print got — its layer, the plate's layer count, its progress — is
    ``completion``, the completion event's own figures (``tray_split.CompletionSnapshot``);
    without it, only the captured ``last_layer_num`` / ``last_progress``. The printer is
    never asked again: by now it may be running the next print.

    Slot-to-tray mapping priority (both dispatched sources before the live one —
    AMS filament backup rewrites the live MQTT field to the substitute tray):
    1. Stored ams_mapping from print command (reprints/direct prints)
    2. Queue item ams_mapping (for queue-initiated prints)
    3. MQTT mapping field from printer state (universal, all print sources)
    4. tray_now from printer state (for single-filament non-queue prints)
    5. Position-based default using sorted available tray IDs (handles external spools)
    6. Default mapping: slot_id - 1 = global_tray_id (last resort)
    """
    track_layout = _printer_layout(printer_manager, printer_id)
    from backend.app.core.config import settings as app_settings
    from backend.app.models.archive import PrintArchive
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.services.print_file_analysis import get_print_file_analysis

    archive = archive_snapshot
    if archive is None:
        result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
        archive = result.scalar_one_or_none()
    if not archive or not archive.file_path:
        logger.info("[UsageTracker] 3MF: archive %s has no file_path, skipping", archive_id)
        return []

    if expected_identity is not None and archive.recovery_identity != expected_identity:
        raise _UsageArchiveChanged()
    expected_identity = archive.recovery_identity

    archive_plate_index = archive.plate_index
    file_path = app_settings.base_dir / archive.file_path

    # Scope the extract to the dispatched plate (#1697). ``archive.plate_index``
    # is our authoritative "which plate ran" record — set by the dispatcher for
    # queue and direct prints alike, in the same 1-based convention the parser
    # expects. Without it a single-plate job from a multi-plate 3MF debits the
    # spool for every plate's filament. None (external/screen prints where we
    # can't know the plate) → whole-file sum, unchanged.
    if analysis_attempted:
        analysis = file_analysis
    else:
        # Normal completion owns its short-lived session.  The historical
        # reconcile caller supplies its already-acquired finishing analysis so
        # this helper never commits or waits through that caller's transaction.
        await db.commit()
        analysis = await get_print_file_analysis(
            printer_manager,
            printer_id,
            archive_id,
            file_path,
            archive_plate_index,
            expected_identity=expected_identity,
        )
    await _lock_usage_archive(db, archive_id, expected_identity)
    if analysis is None:
        logger.info("[UsageTracker] 3MF analysis unavailable for archive %s", archive_id)
        return []
    filament_usage = analysis.filament_usage
    if not filament_usage:
        logger.info("[UsageTracker] 3MF: no filament usage data in %s", file_path)
        return []

    logger.info("[UsageTracker] 3MF: archive %s, filament_usage=%s", archive_id, filament_usage)

    # --- Resolve slot-to-tray mapping ---
    mapping_source = None

    # 1. Use stored ams_mapping from the print command (reprints/direct prints)
    slot_to_tray = ams_mapping
    if slot_to_tray:
        mapping_source = "print_cmd"

    # 2. Try queue item ams_mapping (queue-initiated prints store the exact mapping)
    #
    # ⚠️ Ranked ABOVE the live MQTT field on purpose: ``mapping`` reports the
    # tray the printer is feeding from *now*, and AMS filament backup rewrites
    # it to the substitute tray when a spool runs dry. Read at completion it
    # names the tray that finished the print, not the one the slicer assigned —
    # so the spool that actually emptied was charged nothing and the backup
    # spool was charged the lot. The queue item's copy is the mapping the print
    # was dispatched with, and it is in the database, so it also survives a
    # restart mid-print.
    # Fetched both as the fallback source AND to un-lose the -1 external
    # markers the send-side remap put into the command mapping — on a
    # dual-external machine only the queue copy still names WHICH external.
    _needs_queue = not slot_to_tray or any(m == -1 for m in slot_to_tray if isinstance(m, int))
    if _needs_queue and archive_id:
        queue_result = await db.execute(
            select(PrintQueueItem)
            .where(PrintQueueItem.archive_id == archive_id)
            .where(PrintQueueItem.status.in_(["printing", "completed", "failed"]))
        )
        # ``.first()``, not ``.scalar_one_or_none()``: a re-print points a second
        # queue item at the same archive, and raising MultipleResultsFound here
        # would cost the print all of its usage tracking.
        queue_item = queue_result.scalars().first()
        if queue_item and queue_item.ams_mapping:
            try:
                queue_map = json.loads(queue_item.ams_mapping)
            except (json.JSONDecodeError, TypeError):
                queue_map = None
            if queue_map and not slot_to_tray:
                slot_to_tray = queue_map
                mapping_source = "queue"
            elif queue_map and slot_to_tray:
                from backend.app.services.spoolman_tracking import unlose_external_markers

                merged = unlose_external_markers(slot_to_tray, queue_map)
                if merged is not slot_to_tray:
                    slot_to_tray = merged
                    mapping_source = "print_cmd+queue_external"

    # 3. Try MQTT mapping field from printer state (universal, all print sources)
    if not slot_to_tray:
        state = printer_manager.get_status(printer_id)
        raw_data = getattr(state, "raw_data", None) if state else None
        if raw_data:
            mqtt_mapping = raw_data.get("mapping")
            decoded = _decode_mqtt_mapping(mqtt_mapping, track_layout)
            if decoded:
                slot_to_tray = decoded
                mapping_source = "mqtt"

    # 4. Color-match 3MF filament slots to AMS trays (for printers without mapping field)
    if not slot_to_tray:
        state = printer_manager.get_status(printer_id)
        raw_data = getattr(state, "raw_data", None) if state else None
        if raw_data:
            matched = _match_slots_by_color(filament_usage, raw_data.get("ams"))
            if matched:
                slot_to_tray = matched
                mapping_source = "color_match"

    logger.info(
        "[UsageTracker] 3MF: slot_to_tray=%s (source: %s)",
        slot_to_tray,
        mapping_source or "none",
    )

    # 5. For single-filament non-queue prints, use tray_now from printer state
    #    Priority: tray_change_log (multi-tray split) > tray_now_at_start > current tray_now
    #              > last_loaded_tray > vt_tray check
    #
    # tray_change_log evidence wins over slot_to_tray when present: if the
    # printer fed from multiple trays mid-print (AMS auto-fallback when one
    # spool runs out, #957), the slicer's mapping captured at print start is
    # stale and must be replaced with per-layer split attribution. The pre-fix
    # gate ``not slot_to_tray and len(nonzero_slots) == 1`` only allowed the
    # splitter to run when the slicer mapping had been lost — so the actual
    # fallback case (slot_to_tray populated by every print_cmd) silently
    # double-credited.
    nonzero_slots = [u for u in filament_usage if u.get("used_g", 0) > 0]
    # One slot or several is asked of the slots the print FEEDS: a support filament the slicer
    # weighs at 0.00 g and marks used is one of them, and with it the chronology also holds
    # that tray's loads -- splitting the weighed slot over it charged the support spool part of
    # it (upstream #3939, C26). The tray_now fallback without a mapping stays on the weighed
    # slots, as upstream's: without a mapping a 0 g slot names no tray.
    from backend.app.utils.usage_attribution import fed_slots

    fed = fed_slots(filament_usage)
    single_filament = len(fed) == 1
    tray_now_override: int | None = None
    tray_changes: list[tuple[int, int]] = []  # [(global_tray_id, layer_num), ...]
    sole_tray: int | None = None
    # A multi-filament print's per-slot plan (G03 §H2-§H3); None for a single-filament print.
    plan = None
    state = (
        printer_manager.get_status(printer_id)
        if single_filament or (not slot_to_tray and len(nonzero_slots) == 1)
        else None
    )
    # The reels the journal froze, for "the same filament" where the start snapshot is silent (G03 §H0).
    reels = await journal_reels(db, journal_events) if fed else {}
    if single_filament:
        # Normalized: an entry followed by another on the same layer fed nothing
        # the layer number can see (a BMCU reports tray_now=254 for a moment on
        # every load). Read at full resolution, those blips sent a same-tray
        # refill down the tray split and lost the new reel's share.
        from backend.app.utils.usage_attribution import (
            chronology_splits,
            chronology_with_journal,
            normalize_tray_changes,
            print_chronology,
            sole_feeding_tray,
        )

        # The journal's unknown feed governs a memory that never heard of it (post-rebuild F5) —
        # and with no memory of this print, the journal is the chronology (F6, G03 §H6).
        memory, live_raw = _closing_print_memory(printer_id, archive_id, state, owner_only=owner_only)
        # A passing external input is the tail of the tray before it (G03 §H4).
        raw_tray_log = print_chronology(
            chronology_with_journal(memory, journal_events),
            fed=fed,
            slot_to_tray=slot_to_tray,
            snapshot=start_snapshot,
            live_raw=live_raw,
            journal_events=journal_events,
            reels=reels,
        )
        tray_changes = normalize_tray_changes(raw_tray_log)
        sole_tray = sole_feeding_tray(raw_tray_log)
        if sole_tray is None and len(raw_tray_log) == 1:
            backup = emptied_start_backup_of(
                raw_tray_log,
                fed[0],
                slot_to_tray,
                start_mapping=mapping_source in _START_MAPPING_SOURCES,
                start_snapshot=start_snapshot,
                journal_events=journal_events,
                reels=reels,
            )
            if backup is not None:
                # #3840 (G03 §H5): the mapped reel was empty and its backup fed from the start.
                logger.info("[UsageTracker] 3MF: mapped reel empty at the start; tray %d fed the print", backup)
                sole_tray, tray_changes = backup, []
    elif len(fed) > 1:
        # Multi-material print: every filament change moves tray_now, so the log is read per
        # slot (G03 §H2): each fed slot's own chronology, its backups by the feed path and the
        # filament, the journal judged against it. A slot the plan refuses keeps today's
        # attribution — its journal (§H3), else its mapping — and the log line says why.
        from backend.app.utils.usage_attribution import chronology_with_journal, slot_plan

        memory, live_raw = _closing_print_memory(
            printer_id, archive_id, printer_manager.get_status(printer_id), owner_only=owner_only
        )
        plan = slot_plan(
            chronology_with_journal(memory, journal_events),
            fed=fed,
            slot_to_tray=slot_to_tray,
            start_mapping=mapping_source in _START_MAPPING_SOURCES,
            snapshot=start_snapshot,
            journal_events=journal_events or [],
            live_raw=live_raw,
            reels=reels,
        )
        _log_slot_plan("[UsageTracker]", archive_id, plan)

    from backend.app.utils.usage_attribution import chronology_splits

    if chronology_splits(tray_changes):
        # Multi-tray usage detected — splitting takes over regardless of
        # slot_to_tray. Path 2 (AMS remain%-delta fallback) then naturally
        # skips both trays because they're already in handled_trays after
        # splitting, eliminating the double-credit.
        logger.info("[UsageTracker] 3MF: tray change log: %s (will split weight)", tray_changes)
    elif sole_tray is not None:
        # The log moved, but every move except one fed nothing: that one tray fed
        # the whole print, and as the split's evidence it outranks the mapping.
        tray_now_override = sole_tray
        logger.info("[UsageTracker] 3MF: tray change log collapses to tray %d (fed the whole print)", sole_tray)
    elif not slot_to_tray and len(nonzero_slots) == 1:
        if 0 <= tray_now_at_start <= 254:
            # Try tray_now_at_start first (captured at print start)
            tray_now_override = tray_now_at_start
            logger.info("[UsageTracker] 3MF: using tray_now_at_start=%d (single-filament fallback)", tray_now_at_start)
        elif state and names_loaded_source(state.tray_now, state):
            # Current state is valid (printer didn't retract yet); on a direct rack
            # 255 when its snow said PrintTool 1's input
            tray_now_override = state.tray_now
            logger.info("[UsageTracker] 3MF: using current tray_now=%d", state.tray_now)
        elif state and 0 <= state.last_loaded_tray <= 253:
            # Last valid tray before retract (H2D retracts before completion callback)
            tray_now_override = state.last_loaded_tray
            logger.info("[UsageTracker] 3MF: using last_loaded_tray=%d (post-retract fallback)", state.last_loaded_tray)
        elif state and state.tray_now == 255 and not state_is_direct_rack(state):
            # 255 = "no filament" on legacy printers, but valid 2nd external spool on H2-series.
            # Not on a direct rack: every one lists an input 255; its snow decided above.
            vt_tray = state.raw_data.get("vt_tray") or []
            if any(int(vt.get("id", 0)) == 255 for vt in vt_tray if isinstance(vt, dict)):
                tray_now_override = state.tray_now
                logger.info("[UsageTracker] 3MF: using tray_now=255 (H2-series external spool)")
        if tray_now_override is None:
            logger.info(
                "[UsageTracker] 3MF: no valid tray_now (at_start=%d, current=%s, last_loaded=%s)",
                tray_now_at_start,
                state.tray_now if state else "N/A",
                state.last_loaded_tray if state else "N/A",
            )

    # One boundary for the whole completion, from the event alone — every slot and both split
    # paths divide up to it, and the layer the partial weight is estimated at is the same one.
    snapshot = (
        completion
        if completion is not None
        else CompletionSnapshot.from_event({"last_layer_num": last_layer_num, "last_progress": last_progress})
    )
    bound = printed_bound(completed=status == "completed", snapshot=snapshot)

    # Scale factor for partial prints (failed/aborted)
    if status == "completed":
        scale = 1.0
    else:
        # Firmware resets progress to 0 on cancel — the captured value stands in for it.
        progress = snapshot.progress_percent or 0.0
        if not snapshot.progress and snapshot.captured_progress:
            logger.info("[UsageTracker] 3MF: using last_progress=%.1f (firmware reset current to 0)", progress)
        scale = max(0.0, min(progress / 100.0, 1.0))

    # Per-layer gcode accuracy for partial prints
    layer_grams: dict[int, float] | None = None
    if status != "completed":
        current_layer = bound.layer or 0
        if bound.source == "captured":
            logger.info("[UsageTracker] 3MF: using last_layer_num=%d (firmware reset current to 0)", current_layer)
        if current_layer > 0:
            try:
                layer_usage = analysis.layer_usage
                if layer_usage:
                    # Progress fraction of the slot's own gcode timeline x the
                    # slicer estimate — NOT absolute gcode grams. Flush/purge on
                    # every filament change happens inside firmware macros and
                    # never appears as gcode extrusion, so the absolute figure
                    # under-charged a cancelled swap-heavy print ~7x (measured
                    # 2026-08-28: slicer totals 46.35 g vs 6.8 g of E-moves).
                    # One function with the Spoolman writer, so a stopped
                    # print weighs the same in both backends.
                    from backend.app.utils.threemf_tools import partial_slot_grams

                    layer_grams = partial_slot_grams(filament_usage, layer_usage, current_layer)
            except Exception:
                pass  # Fall back to linear scaling

    if plan is not None:
        # Each runout's purge to the lowest slot of its tray this booking charges grams (G03 §H2, N5): a
        # slot a stopped print had not reached by its stop is charged nothing, and the purge with it.
        from backend.app.utils.usage_attribution import slice_grams

        plan = plan.charged_as(
            {
                slot: layer_grams[slot] if layer_grams and slot in layer_grams else grams * scale
                for slot, grams in slice_grams(fed).items()
            }
        )

    results = []
    # File slots this pass has charged (or split): every slot is charged its own grams exactly once.
    # A multi-plate file whose plate is unknown lists a slot once per plate, and only its first listing
    # counts. This, not the tray, is what a repeat is recognised by: two DIFFERENT slots may share one
    # tray (a slicer-sent print with two filaments on one spool), and each is owed its own charge
    # (upstream 384903328, #3230).
    charged_slots: set[int] = set()
    # Trays some earlier writer covered before this pass: never charged again here, whatever names them.
    covered_before = frozenset(handled_trays)

    # Weighed rows first: with the plate unknown every plate's rows are listed, and a slot at 0 g
    # on one plate must not take the place of the slot another plate weighs (upstream #3939).
    for usage in sorted(filament_usage, key=lambda u: (u.get("used_g") or 0) <= 0):
        slot_id = usage.get("slot_id", 0)
        used_g = usage.get("used_g", 0)
        if used_g < 0:
            continue

        # --- Mid-print tray switch: split weight across feed intervals ---
        # The intervals are the tray chronology projected over the journal's
        # spool identities, shared with the Spoolman writer
        # (``utils.usage_attribution.feed_intervals``) so both inventory
        # backends attribute every interval identically (#1793). Each interval
        # is charged exactly once — a tray the print returns to is charged
        # again for its new stretch, to the reel that sat in it then; skipping
        # it as "already handled" lost that stretch (BMCU refill, 2026-10-21).
        # A multi-filament print splits a slot by its own chronology (G03 §H2), never the print's.
        slot_changes = plan.changes.get(slot_id, []) if plan is not None else tray_changes
        if used_g > 0 and chronology_splits(slot_changes):
            if slot_id in charged_slots:
                continue  # the same file slot listed again (the plate unknown): split once
            charged_slots.add(slot_id)
            # Compute total weight for this slot (same logic as normal path)
            if layer_grams and slot_id in layer_grams:
                total_weight = layer_grams[slot_id]
            else:
                total_weight = used_g * scale

            if total_weight <= 0:
                continue

            from backend.app.utils.usage_attribution import (
                UNKNOWN_FEED,
                add_autoswitch_purge,
                feed_intervals,
                not_recorded_tray,
            )

            layer_intervals = feed_intervals(slot_changes, journal_events or [])
            # Every tray of this slot's stretches is this split's, whatever share it ends up
            # with: a stretch that printed nothing or went unrecorded is not the remain-delta
            # fallback's to charge afterwards.
            handled_trays.update(
                _global_tray_key(iv.tray, track_layout) for iv in layer_intervals if iv.tray != UNKNOWN_FEED
            )
            split = split_weight(
                [iv.start_layer for iv in layer_intervals], total_weight, slot_id, analysis.layer_usage, bound
            )
            if split is None:
                owner = sole_owner([(iv.start_layer, iv.spool_id if iv.frozen else None) for iv in layer_intervals])
                if owner is None:
                    # Nothing the printer reported tells how to divide the grams between the
                    # reels, and a share would be a guess — the slot is not recorded.
                    logger.info(
                        "[UsageTracker] 3MF split: slot %d — no printed boundary (%s) to divide %.1fg by, not recorded",
                        slot_id,
                        bound.source,
                        total_weight,
                    )
                    if uncharged is not None:
                        uncharged.append(
                            (not_recorded_tray([iv.tray for iv in layer_intervals]), round(float(total_weight), 2))
                        )
                    interval_grams = [0.0] * len(layer_intervals)
                else:  # one reel fed every stretch: the whole weight is its, divided or not
                    interval_grams = [float(total_weight)] + [0.0] * (len(layer_intervals) - 1)
            else:
                interval_grams = list(split.grams)
                if split.unknown_start > 0:
                    # Printed before the first boundary: no stretch names its tray.
                    handled_trays.update(_every_ams_tray_key(state))
                    if uncharged is not None:
                        uncharged.append((UNKNOWN_FEED, round(split.unknown_start, 2)))
            # A purge whose backup normalized away comes back as an interval of
            # its own, after the layer intervals.
            intervals, interval_grams = add_autoswitch_purge(
                layer_intervals,
                interval_grams,
                journal_events or [],
                runout_purge_grams,
                runouts=plan.purge_runouts(slot_id) if plan is not None else None,
            )
            if any(iv.tray == UNKNOWN_FEED for iv in intervals):
                # Nobody saw what fed part of this slot — a stretch, or the purge of a backup
                # nobody saw: no remain-delta fallback may charge those grams to a tray after
                # they were reported as not recorded.
                handled_trays.update(_every_ams_tray_key(state))

            for seg_idx, (interval, segment_grams) in enumerate(zip(intervals, interval_grams, strict=True)):
                if segment_grams <= 0:
                    continue

                tray_global = interval.tray
                # Convert global tray ID to (ams_id, tray_id)
                seg_ams_id, seg_tray_id = track_layout.slot_key(tray_global)

                seg_key = (seg_ams_id, seg_tray_id)
                seg_start_layer = interval.start_layer
                is_last = seg_idx + 1 >= len(layer_intervals)
                logger.info(
                    "[UsageTracker] 3MF split: segment %d tray=%d (AMS%d-T%d) layers %d-%s -> %.1fg",
                    seg_idx,
                    tray_global,
                    seg_ams_id,
                    seg_tray_id,
                    seg_start_layer,
                    intervals[seg_idx + 1].start_layer if not is_last else "end",
                    segment_grams,
                )

                if interval.frozen:
                    # The journal names this interval's reel; an unknown one stays
                    # unattributed — never filled from the live slot against a
                    # journal boundary.
                    seg_spool_id = interval.spool_id
                    if seg_spool_id is None:
                        logger.info(
                            "[UsageTracker] 3MF split: segment %d from layer %d has no attributable spool "
                            "(printer %d tray %d) — %.1fg uncharged rather than guessed",
                            seg_idx,
                            seg_start_layer,
                            printer_id,
                            tray_global,
                            segment_grams,
                        )
                        handled_trays.add(seg_key)
                        if uncharged is not None:
                            uncharged.append((tray_global, round(float(segment_grams), 2)))
                        continue
                else:
                    seg_spool_id = await _resolve_spool_id_for_tray(
                        printer_id=printer_id,
                        ams_id=seg_ams_id,
                        tray_id=seg_tray_id,
                        db=db,
                        spool_assignments_snapshot=spool_assignments,
                        print_started_at=print_started_at,
                    )
                if seg_spool_id is None:
                    logger.warning(
                        "[UsageTracker] 3MF split: no spool at printer %d AMS%d-T%d — %.1f g not charged",
                        printer_id,
                        seg_ams_id,
                        seg_tray_id,
                        segment_grams,
                    )
                    if uncharged is not None:
                        uncharged.append((tray_global, round(float(segment_grams), 2)))
                    continue

                spool_result = await db.execute(_spool_charge_stmt(seg_spool_id))
                spool = spool_result.scalar_one_or_none()
                if not spool:
                    # The spool was deleted since it was named: said, not dropped.
                    if uncharged is not None:
                        uncharged.append((tray_global, round(float(segment_grams), 2)))
                    continue

                spool.weight_used = (spool.weight_used or 0) + segment_grams
                spool.last_used = datetime.now(timezone.utc)
                await _warn_if_low_stock(db, spool, printer_id, tray_global)

                percent = round(segment_grams / (spool.label_weight or 1000) * 100)

                cost = None
                cost_per_kg = spool.cost_per_kg if spool.cost_per_kg is not None else default_filament_cost
                if cost_per_kg > 0:
                    cost = round((segment_grams / 1000.0) * cost_per_kg, 2)

                history = SpoolUsageHistory(
                    spool_id=spool.id,
                    printer_id=printer_id,
                    print_name=print_name,
                    weight_used=round(segment_grams, 1),
                    percent_used=percent,
                    status=status,
                    cost=cost,
                    archive_id=archive_id,
                )
                db.add(history)

                handled_trays.add(seg_key)
                results.append(
                    {
                        "spool_id": spool.id,
                        "weight_used": round(segment_grams, 1),
                        "percent_used": percent,
                        "ams_id": seg_ams_id,
                        "tray_id": seg_tray_id,
                        "material": spool.material,
                        "cost": cost,
                        "slot_id": slot_id,
                        "color": _spool_color_to_hex(spool.rgba),
                    }
                )

                logger.info(
                    "[UsageTracker] Spool %d consumed %.1fg (3MF split seg%d) on printer %d AMS%d-T%d (%s)",
                    spool.id,
                    segment_grams,
                    seg_idx,
                    printer_id,
                    seg_ams_id,
                    seg_tray_id,
                    status,
                )

            continue  # Skip normal single-tray processing for this slot

        # Map 3MF slot_id to physical (ams_id, tray_id) using resolved mapping
        tray_is_a_guess = False
        slot_override = plan.sole.get(slot_id, tray_now_override) if plan is not None else tray_now_override
        if slot_override is not None:
            # Single-filament non-queue print: use actual tray from printer state; a multi-filament
            # slot the #3840 predecessor fed from its start (G03 §H2): that backup.
            global_tray_id = slot_override
        else:
            # Explicit mapping (print command, MQTT, queue, color match)
            global_tray_id = None
            if slot_to_tray and slot_id <= len(slot_to_tray):
                mapped = slot_to_tray[slot_id - 1]
                if isinstance(mapped, int) and mapped >= 0:
                    global_tray_id = mapped
                    if mapped == 0:
                        # On an AMS-less machine BambuStudio remaps the
                        # external to 0 with use_ams=False ("No AMS detected"
                        # on our send path) — honour 0 as AMS0-T0 only where
                        # that tray actually exists, else it is the external
                        # in disguise (2026-08-24: four minis).
                        _lookup = _machine_tray_lookup(printer_manager, printer_id)
                        if _lookup is not None and 0 not in _lookup:
                            for _ext_id in (254, 255):
                                if _ext_id in _lookup:
                                    global_tray_id = _ext_id
                                    break
                elif mapped == -1:
                    # ``-1`` means the EXTERNAL holder — BambuStudio converts
                    # 254/255 to -1 in ams_mapping before sending the print
                    # command. Spoolman's _resolve_global_tray_id has honoured
                    # that since upstream #1276; this path fell through to the
                    # position-based default below and charged the first AMS
                    # reel for an external print (P1S, 2026-08-24). Never let
                    # an explicit external marker reach that default.
                    _lookup = _machine_tray_lookup(printer_manager, printer_id)
                    if _lookup is not None:
                        for _ext_id in (254, 255):
                            if _ext_id in _lookup:
                                global_tray_id = _ext_id
                                break
                        # ``-1`` does not say WHICH holder. With two of them the first is a
                        # guess: a second ``-1`` filament is not added to the same spool on it.
                        tray_is_a_guess = 254 in _lookup and 255 in _lookup
                    if global_tray_id is None:
                        global_tray_id = 254
            # Position-based default: sort available tray IDs so external spools (254/255)
            # naturally follow standard AMS trays, matching slicer slot numbering
            if global_tray_id is None:
                tray_is_a_guess = True
                _state = printer_manager.get_status(printer_id)
                _raw = getattr(_state, "raw_data", None) if _state else None
                if _raw:
                    from backend.app.services.print_usage_journal import slot_presence_by_tray
                    from backend.app.services.spoolman_tracking import build_ams_tray_lookup

                    # Skip AMS slots the machine does not offer: BambuStudio and
                    # OrcaSlicer compact the slot list, so the 3MF's slot N is the
                    # Nth OCCUPIED tray, not the Nth physical position. Without
                    # this, a "3 AMS loaded + 1 empty + external" layout routed the
                    # slicer's 4th filament into the empty AMS slot and the
                    # external's usage was never recorded (#1607). vt_tray entries
                    # are already filtered inside build_ams_tray_lookup.
                    # ⚠️ Occupancy is the presence sensor, never the filament type
                    # — see ``loaded_trays_in_slicer_order``.
                    _lookup = build_ams_tray_lookup(_raw)
                    available_trays = loaded_trays_in_slicer_order(_lookup, slot_presence_by_tray(_raw))
                    if slot_id <= len(available_trays):
                        global_tray_id = available_trays[slot_id - 1]
            # Final fallback: slot_id - 1 (legacy, works for pure AMS without external spools)
            if global_tray_id is None:
                global_tray_id = slot_id - 1

        # External spool: ams_id=255 (sentinel), tray_id its stored index; AMS-HT
        # its own unit; a rack AMS by the printer's layout (utils/tray_ids).
        ams_id, tray_id = track_layout.slot_key(global_tray_id)

        logger.info(
            "[UsageTracker] 3MF: slot_id=%d -> global_tray=%d -> AMS%d-T%d (used_g=%.1f, tray_now_override=%s)",
            slot_id,
            global_tray_id,
            ams_id,
            tray_id,
            used_g,
            tray_now_override,
        )

        key = (ams_id, tray_id)
        if slot_id in charged_slots or key in covered_before:
            continue  # the same file slot listed again, or a tray covered before this pass
        if used_g <= 0:
            # The slicer lists the slot but weighs it at 0.00 g: a support filament used for a
            # few millimetres (upstream #3939, C26). Nothing to charge, and that is the answer for
            # its tray too: left open, the remain% fallback charged the tray from its AMS reading
            # at the end, which after the firmware cleared the tray was 0% -- half a spool. Only
            # a tray the mapping names is settled: never a guess by position or by colour, never
            # the single-filament tray_now override (another slot's), and only beside a weighed
            # slot (a slice that weighs nothing gives no estimate). The slot itself is never
            # taken (``charged_slots``): a plate that weighs it is still charged.
            if (
                usage.get("slicer_used")
                and nonzero_slots
                and not tray_is_a_guess
                and tray_now_override is None
                and mapping_source != "color_match"
            ):
                handled_trays.add(key)
            logger.info(
                "[UsageTracker] 3MF: slot_id=%d weighs 0 g in the slice, nothing charged to AMS%d-T%d",
                slot_id,
                ams_id,
                tray_id,
            )
            continue
        tray_already_charged = key in handled_trays
        if tray_already_charged and tray_is_a_guess:
            # Nothing names this slot's tray; its position among the loaded trays is a guess, and the
            # guess lands on a tray another slot was charged to. Not charged a second time on a guess --
            # and said, instead of dropped.
            missed_grams = layer_grams[slot_id] if layer_grams and slot_id in layer_grams else used_g * scale
            logger.warning(
                "[UsageTracker] 3MF: slot %d has no mapped tray and its position names AMS%d-T%d, already "
                "charged for another slot — %.1f g not charged",
                slot_id,
                ams_id,
                tray_id,
                missed_grams,
            )
            if uncharged is not None and missed_grams > 0:
                uncharged.append((global_tray_id, round(float(missed_grams), 2)))
            continue

        # --- Journal-driven split: a runout on this slot's tray ---
        # Spool-change boundaries with ids frozen at event time. Takes over
        # only when the tray-change split above didn't (that one owns
        # single-slot multi-tray prints); the boundary math is the same
        # helper, so the two cannot drift.
        journal_segs = (
            journal_boundaries_for_tray(journal_events, global_tray_id, plan.search if plan is not None else None)
            if journal_events and not chronology_splits(slot_changes)
            else []
        )
        # One segment is a real answer, not "no split": it is the whole print on
        # the spool that fed it when the mapped slot was empty from the start
        # (see ``journal_boundaries_for_tray``). ``split_weight`` gives a single
        # boundary from layer 0 the whole weight.
        if journal_segs:
            if layer_grams and slot_id in layer_grams:
                total_weight = layer_grams[slot_id]
            else:
                total_weight = used_g * scale
            if total_weight <= 0:
                continue

            handled_trays.add(key)
            charged_slots.add(slot_id)
            split = split_weight(
                [start for start, _, _ in journal_segs], total_weight, slot_id, analysis.layer_usage, bound
            )
            if split is None:
                if sole_owner([(start, spool) for start, spool, _ in journal_segs]) is None:
                    logger.info(
                        "[UsageTracker] 3MF journal split: tray %d — no printed boundary (%s) to divide %.1fg "
                        "between its reels, not recorded",
                        global_tray_id,
                        bound.source,
                        total_weight,
                    )
                    if uncharged is not None:
                        uncharged.append((global_tray_id, round(float(total_weight), 2)))
                    seg_grams = [0.0] * len(journal_segs)
                else:  # one reel fed every stretch: the whole weight is its, divided or not
                    seg_grams = [float(total_weight)] + [0.0] * (len(journal_segs) - 1)
            else:
                seg_grams = list(split.grams)
                if split.unknown_start > 0 and uncharged is not None:
                    uncharged.append((global_tray_id, round(split.unknown_start, 2)))
            # The emergency-swap purge is the tray's, once: not again for a second slot sharing it. With
            # a plan its owner takes it, whichever slot of the tray came first (G03 §H2, N5).
            _purge = (
                0.0
                if tray_already_charged and plan is None
                else _autoswitch_purge_for_tray(
                    journal_events or [],
                    global_tray_id,
                    runout_purge_grams,
                    plan.purge_runouts(slot_id) if plan is not None else None,
                )
            )
            if _purge > 0 and len(seg_grams) > 1:
                seg_grams[1] += _purge

            for (seg_start, seg_spool_id, _), segment_grams in zip(journal_segs, seg_grams, strict=True):
                if segment_grams <= 0:
                    continue
                if seg_spool_id is None:
                    logger.info(
                        "[UsageTracker] 3MF journal split: segment from layer %d has no attributable spool "
                        "(printer %d tray %d) — %.1fg uncharged rather than guessed",
                        seg_start,
                        printer_id,
                        global_tray_id,
                        segment_grams,
                    )
                    if uncharged is not None:
                        uncharged.append((global_tray_id, round(float(segment_grams), 2)))
                    continue
                spool_result = await db.execute(_spool_charge_stmt(seg_spool_id))
                spool = spool_result.scalar_one_or_none()
                if not spool:
                    if uncharged is not None:
                        uncharged.append((global_tray_id, round(float(segment_grams), 2)))
                    continue

                spool.weight_used = (spool.weight_used or 0) + segment_grams
                spool.last_used = datetime.now(timezone.utc)
                await _warn_if_low_stock(db, spool, printer_id, global_tray_id)

                percent = round(segment_grams / (spool.label_weight or 1000) * 100)
                cost = None
                cost_per_kg = spool.cost_per_kg if spool.cost_per_kg is not None else default_filament_cost
                if cost_per_kg > 0:
                    cost = round((segment_grams / 1000.0) * cost_per_kg, 2)

                db.add(
                    SpoolUsageHistory(
                        spool_id=spool.id,
                        printer_id=printer_id,
                        print_name=print_name,
                        weight_used=round(segment_grams, 1),
                        percent_used=percent,
                        status=status,
                        cost=cost,
                        archive_id=archive_id,
                    )
                )
                results.append(
                    {
                        "spool_id": spool.id,
                        "weight_used": round(segment_grams, 1),
                        "percent_used": percent,
                        "ams_id": ams_id,
                        "tray_id": tray_id,
                        "material": spool.material,
                        "cost": cost,
                        "slot_id": slot_id,
                        "color": _spool_color_to_hex(spool.rgba),
                    }
                )
                logger.info(
                    "[UsageTracker] Spool %d consumed %.1fg (journal split from layer %d) on printer %d tray %d (%s)",
                    spool.id,
                    segment_grams,
                    seg_start,
                    printer_id,
                    global_tray_id,
                    status,
                )

            handled_trays.add(key)
            continue

        spool_id = await _resolve_spool_id_for_tray(
            printer_id=printer_id,
            ams_id=ams_id,
            tray_id=tray_id,
            db=db,
            spool_assignments_snapshot=spool_assignments,
            print_started_at=print_started_at,
        )
        if spool_id is None:
            # WARNING, not INFO (audit D4, upstream #2812): everything before this
            # succeeded — the 3MF, the grams, the tray — and the print still reports
            # success while this filament is never charged. The caller turns the
            # collected list into one notification per print.
            missed_grams = layer_grams[slot_id] if layer_grams and slot_id in layer_grams else used_g * scale
            logger.warning(
                "[UsageTracker] 3MF: no spool assignment at printer %d AMS%d-T%d — %.1f g not charged",
                printer_id,
                ams_id,
                tray_id,
                missed_grams,
            )
            if uncharged is not None and missed_grams > 0:
                uncharged.append((global_tray_id, round(float(missed_grams), 2)))
            continue

        # Load spool
        spool_result = await db.execute(_spool_charge_stmt(spool_id))
        spool = spool_result.scalar_one_or_none()
        if not spool:
            missed_grams = layer_grams[slot_id] if layer_grams and slot_id in layer_grams else used_g * scale
            if uncharged is not None and missed_grams > 0:
                uncharged.append((global_tray_id, round(float(missed_grams), 2)))
            continue

        # Use per-layer grams if available, otherwise linear scale
        if layer_grams and slot_id in layer_grams:
            weight_grams = layer_grams[slot_id]
        else:
            weight_grams = used_g * scale

        if weight_grams <= 0:
            continue

        # Update spool
        spool.weight_used = (spool.weight_used or 0) + weight_grams
        spool.last_used = datetime.now(timezone.utc)
        await _warn_if_low_stock(db, spool, printer_id, global_tray_id)

        percent = round(weight_grams / (spool.label_weight or 1000) * 100)

        # Calculate cost for this usage
        cost = None
        cost_per_kg = spool.cost_per_kg if spool.cost_per_kg is not None else default_filament_cost
        if cost_per_kg > 0:
            cost = round((weight_grams / 1000.0) * cost_per_kg, 2)

        # Insert usage history record
        history = SpoolUsageHistory(
            spool_id=spool.id,
            printer_id=printer_id,
            print_name=print_name,
            weight_used=round(weight_grams, 1),
            percent_used=percent,
            status=status,
            cost=cost,
            archive_id=archive_id,
        )
        db.add(history)

        handled_trays.add(key)
        charged_slots.add(slot_id)
        results.append(
            {
                "spool_id": spool.id,
                "weight_used": round(weight_grams, 1),
                "percent_used": percent,
                "ams_id": ams_id,
                "tray_id": tray_id,
                "material": spool.material,
                "cost": cost,
                "slot_id": slot_id,
                "color": _spool_color_to_hex(spool.rgba),
            }
        )

        # Determine mapping source for debug logging
        if tray_now_override is not None:
            map_src = ", tray_now"
        elif mapping_source:
            map_src = f", {mapping_source}_map"
        else:
            map_src = ""
        logger.info(
            "[UsageTracker] Spool %d consumed %.1fg (3MF%s%s) on printer %d AMS%d-T%d (%s)",
            spool.id,
            weight_grams,
            " per-layer" if (layer_grams and slot_id in layer_grams) else (f" scaled {scale:.0%}" if scale < 1 else ""),
            map_src,
            printer_id,
            ams_id,
            tray_id,
            status,
        )

    if plan is not None:
        # G03 §H2a: no remain% fallback charges a tray of the owner table, whatever this pass gave it.
        handled_trays.update(_global_tray_key(tray, track_layout) for tray in plan.owners if tray >= 0)

    # --- Adopt the matched inventory spools' colours for the archive (#1494) ---
    # The archive's filament_color was set from the slicer's 3MF at creation
    # time; now that every used slot has been resolved to an inventory spool,
    # the curated spool colour is authoritative. Committed by the caller.
    if archive is not None:
        spool_colors = _archive_colors_from_spools(filament_usage, results)
        if spool_colors:
            joined = ",".join(spool_colors)
            if joined != archive.filament_color:
                logger.info(
                    "[UsageTracker] 3MF: archive %s filament_color %r -> %r (from inventory spools)",
                    archive_id,
                    archive.filament_color,
                    joined,
                )
                archive.filament_color = joined

        # --- Adopt the matched inventory spools' materials too (#2563) ---
        # A slot hand-mapped in the Print dialog to a differently-typed loaded
        # spool than it was sliced for (a PLA slice routed to the only loaded PETG
        # slot) otherwise stays filed under the sliced material in the archive
        # card, the material filter and the Statistics material graphs — even
        # though the correct spool was debited. Same reasoning as the colour
        # adoption above. Note the separator: ``archive.py`` writes filament_type
        # comma-SPACE joined (filament_color is comma-only) and the frontend
        # material graphs split on ', ', so a bare comma would collapse
        # "PLA, PETG" into one bogus material bucket. Committed by the caller.
        spool_types = _archive_types_from_spools(filament_usage, results)
        if spool_types:
            joined_types = ", ".join(spool_types)
            if joined_types != archive.filament_type:
                logger.info(
                    "[UsageTracker] 3MF: archive %s filament_type %r -> %r (from inventory spools)",
                    archive_id,
                    archive.filament_type,
                    joined_types,
                )
                archive.filament_type = joined_types

    return results
