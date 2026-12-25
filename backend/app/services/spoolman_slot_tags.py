"""The reel a Spoolman slot row was made for, and what happens when another one takes its place (upstream #4005).

A spool without a tag is given to its slot by hand, and the slot row
(``spoolman_slot_assignments``) is then the only thing that says which spool a print from
that slot uses. When the reel was taken out and one with an RFID tag put straight in, the
slot never read empty: the row stayed, and the new reel's prints were charged to the old
spool -- by the usage report's fallback when no Spoolman spool has the tag, and by the
usage journal's frozen numbers even when one has.

Upstream drops the row of a slot whose tag no spool has. That also takes away a spool a
person gave, on purpose, to a reel with a tag Spoolman does not know. So a row here keeps
what its slot read when it was made (``tray_tag``, m328):

- the tags of the reel, in every form the AMS and Spoolman hold them;
- ``''`` -- the slot held filament and read no tag;
- NULL -- not known: a row from before m328, or one made while the printer was away or the
  slot had nothing set.

The rule (:func:`settle`), asked by the automatic AMS pass and by both Sync buttons:

- the slot reads a tag that is not among the recorded ones: another reel went in, and the
  row goes -- unless the tag is one of the row's own spool, whose tag was only read late;
- the slot reads no tag: nothing is said about the reel (a tag may be unreadable), the row
  stays;
- NULL takes the reading of its slot: such a row is judged from then on, never by the
  first reading;
- never while a print is running or its filament is being booked: the row is then the
  evidence of what the print used (``spoolman_spool_identity.evidence_held``). They are
  judged when that print is booked (:func:`print_over`) -- the AMS reports nothing new by
  itself then, the next print would freeze the old spool, and with automatic sync off no
  pass comes to what a Sync pressed during the print left. A row whose spool Spoolman did
  not answer about is judged at the next end of a print too, any printer's.

A tag read late looks the same as a swap. A reel whose tag Spoolman does not know, given a
spool while the AMS had not read that tag yet, loses it once the tag is read, as upstream:
the "New filament detected" question follows, and the spool assigned again, now to a slot that
reads the tag, stays. Kept so on purpose -- the other way round a swapped reel would be charged
to the wrong spool and nobody would be told.

An external input has no presence bit, so an empty one proves nothing. One whose spool was
bound with a tag and that holds no filament now has said enough for a Sync button
(``inputs_empty``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from sqlalchemy import delete, select, update

from backend.app.utils.tray_ids import EXTERNAL_AMS_ID, as_int

logger = logging.getLogger(__name__)

Slot = tuple[int, int]  # (ams_id, tray_id) on one printer

# Printers with slot rows still to be judged, each with the external inputs a Sync found empty (``inputs_empty``).
_waiting: dict[int, frozenset[Slot]] = {}
_tasks: set[asyncio.Task] = set()


def recorded(tray: Mapping[str, Any] | None) -> str | None:
    """What a slot row keeps of ``tray``: its reel's tags, ``''`` for a reel without one, None for no reading."""
    from backend.app.services.slot_filament_weight import tray_tags  # noqa: PLC0415

    if not isinstance(tray, Mapping) or not str(tray.get("tray_type") or "").strip():
        return None
    return ",".join(sorted(tray_tags(tray)))


def seen(raw_data: object) -> dict[Slot, str | None]:
    """:func:`recorded` of every slot the printer reports, its external inputs included."""
    from backend.app.services.spool_tag_matcher import external_unit  # noqa: PLC0415

    if not isinstance(raw_data, Mapping):
        return {}
    units = raw_data.get("ams")
    if isinstance(units, Mapping):
        units = units["ams"] if isinstance(units.get("ams"), list) else [{"id": 0, "tray": units.get("tray")}]
    found: dict[Slot, str | None] = {}
    for unit in [*(units if isinstance(units, list) else []), external_unit(raw_data)]:
        if not isinstance(unit, Mapping):
            continue
        ams_id = as_int(unit.get("id"))
        for tray in unit.get("tray") or []:
            tray_id = as_int(tray.get("id")) if isinstance(tray, Mapping) else None
            if ams_id is not None and tray_id is not None:
                found[(ams_id, tray_id)] = recorded(tray)
    return found


def at(printer_id: int, ams_id: int, tray_id: int) -> str | None:
    """:func:`recorded` of a slot now; None while the printer is away -- its last report may be of another reel."""
    from backend.app.services.printer_manager import printer_manager  # noqa: PLC0415

    state = printer_manager.get_status(printer_id)
    if not getattr(state, "connected", False):
        return None
    return seen(getattr(state, "raw_data", None)).get((ams_id, tray_id))


def _another(before: str, now: str) -> bool:
    """Whether the slot reads a tag, and none of the reel the row was made for."""
    return bool(now) and not set(now.split(",")) & set(before.split(","))


async def _held(db, printer_id: int, state) -> bool:
    from backend.app.services import spoolman_spool_identity  # noqa: PLC0415
    from backend.app.services.usage_tracker import print_is_unbooked  # noqa: PLC0415

    return print_is_unbooked(printer_id, state) or await spoolman_spool_identity.evidence_held(db, printer_id)


async def _reads_its_own_tag(client, spools: list[dict], number: int, reading: str) -> bool:
    """Whether ``reading`` is a tag of spool ``number``. Raises when Spoolman does not answer."""
    from backend.app.services.spoolman import SpoolmanNotFoundError, normalize_tag_uid, spool_tag_uids  # noqa: PLC0415

    spool = next((s for s in spools if s.get("id") == number), None)
    if spool is None:
        # Not among the active ones: an archived spool still answers for its reel.
        try:
            spool = await client.get_spool(number)
        except SpoolmanNotFoundError:
            return False
    return bool({normalize_tag_uid(tag) for tag in spool_tag_uids(spool)} & set(reading.split(",")))


async def settle(
    db,
    printer_id: int,
    state,
    client,
    spools: list[dict],
    *,
    proved: Mapping[Slot, tuple[int, str | None]] | None = None,
    inputs_empty: bool = False,
) -> None:
    """Judge this printer's slot rows by the reels its slots hold now; write, commit and announce.

    The caller holds the printer's assignment lock. ``spools`` are Spoolman's active spools as
    the caller read them; ``proved`` -- the spool each slot's tag was found by in this pass, with
    the reading (:func:`recorded`) it was found for. Never raises.
    """
    try:
        await _settle(db, printer_id, state, client, spools, proved or {}, None if inputs_empty else frozenset())
    except Exception:  # noqa: BLE001 -- a row that could not be judged is judged by the next pass
        await db.rollback()
        logger.exception("[SPOOLMAN] Could not judge the slot assignments of printer %s", printer_id)


async def _settle(
    db,
    printer_id: int,
    state,
    client,
    spools: list[dict] | None,
    proved: Mapping[Slot, tuple[int, str | None]],
    inputs: frozenset[Slot] | None,
) -> None:
    """:func:`settle`; the rows it could not judge wait (:func:`print_over`).

    ``spools`` None: read here, once a row needs them. ``inputs`` -- the external inputs whose
    being empty ends their row; None: every one, as a Sync asks.
    """
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment as Row  # noqa: PLC0415
    from backend.app.services import spool_single_slot  # noqa: PLC0415

    if not getattr(state, "connected", False):
        return
    rows = (
        await db.execute(
            select(Row.ams_id, Row.tray_id, Row.spoolman_spool_id, Row.tray_tag).where(Row.printer_id == printer_id)
        )
    ).all()
    live = seen(getattr(state, "raw_data", None))
    readings: list[tuple] = []  # rows that take their slot's reading
    swapped: list[tuple] = []  # rows whose slot reads another reel
    leaving: list = []
    for row in rows:
        slot = (row.ams_id, row.tray_id)
        now = live.get(slot)
        if now is None:
            asked = inputs is None or slot in inputs
            if asked and row.ams_id == EXTERNAL_AMS_ID and slot in live and row.tray_tag:
                leaving.append(row)
        elif row.tray_tag is None:
            readings.append((row, now))
        elif _another(row.tray_tag, now):
            swapped.append((row, now))
    emptied = frozenset((row.ams_id, row.tray_id) for row in leaving)
    held = bool(readings or swapped or leaving) and await _held(db, printer_id, state)
    if held:
        _wait(printer_id, emptied)  # before the next await: the booking that holds them may end during it
    await db.commit()  # no read transaction is carried into the network reads
    if held:
        return
    if swapped and spools is None:
        spools = await client.get_spools()
    for row, now in swapped:
        slot = (row.ams_id, row.tray_id)
        try:
            own = proved.get(slot) == (row.spoolman_spool_id, now) or await _reads_its_own_tag(
                client, spools, row.spoolman_spool_id, now
            )
        except Exception as e:  # noqa: BLE001 -- Spoolman not answering: the row is judged later
            logger.warning("[SPOOLMAN] Slot %s: spool %s could not be read: %s", slot, row.spoolman_spool_id, e)
            _wait(printer_id)
            continue
        if own:
            readings.append((row, now))
        else:
            leaving.append(row)
    if not readings and not leaving:
        return
    if await _held(db, printer_id, state):  # a print began during the network reads
        _wait(printer_id, emptied)
        await db.commit()
        return

    def as_read(row):
        return (
            Row.printer_id == printer_id,
            Row.ams_id == row.ams_id,
            Row.tray_id == row.tray_id,
            Row.spoolman_spool_id == row.spoolman_spool_id,
            Row.tray_tag.is_(None) if row.tray_tag is None else Row.tray_tag == row.tray_tag,
        )

    for row, now in readings:
        await db.execute(
            update(Row).where(*as_read(row)).values(tray_tag=now).execution_options(synchronize_session=False)
        )
    vacated = []
    for row in leaving:
        result = await db.execute(delete(Row).where(*as_read(row)).execution_options(synchronize_session=False))
        if result.rowcount:
            vacated.append((printer_id, row.ams_id, row.tray_id))
            logger.info(
                "[SPOOLMAN] Slot %s/%s/%s: spool %s is no longer assigned, another reel is in the slot",
                printer_id,
                row.ams_id,
                row.tray_id,
                row.spoolman_spool_id,
            )
    await db.commit()
    await spool_single_slot.announce(vacated)


def _wait(printer_id: int, emptied: frozenset[Slot] = frozenset()) -> None:
    _waiting[printer_id] = _waiting.get(printer_id, frozenset()) | emptied


def print_over() -> None:
    """A print is booked: judge the rows that wait, whatever printer's it was.

    Any printer's open accounting window holds every row (``evidence_held``), so the last one
    to close asks for all of them. Rows of a printer that prints on simply wait again.
    """
    from backend.app.services import spoolman_activity  # noqa: PLC0415

    if spoolman_activity.window_open():
        return
    due = dict(_waiting)
    _waiting.clear()
    for waited, emptied in sorted(due.items()):
        task = asyncio.get_running_loop().create_task(
            _judge_waiting(waited, emptied), name=f"spoolman-slot-tags-{waited}"
        )
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


async def _judge_waiting(printer_id: int, emptied: frozenset[Slot]) -> None:
    """The rows that waited, judged now. What cannot be judged waits for the next end of a print."""
    try:
        judged = await _judge_now(printer_id, emptied)
    except Exception:  # noqa: BLE001 -- Spoolman not answering, say
        logger.exception("[SPOOLMAN] Slot assignments of printer %s were not judged after a print", printer_id)
        judged = False
    if not judged:
        _wait(printer_id, emptied)


async def _judge_now(printer_id: int, emptied: frozenset[Slot]) -> bool:
    """False: nothing was asked, and the caller puts the printer back. What is put off here waits already."""
    from backend.app.core.database import async_session  # noqa: PLC0415
    from backend.app.main import _get_ams_assignment_lock  # noqa: PLC0415
    from backend.app.services import spoolman_activity, spoolman_source_changes  # noqa: PLC0415
    from backend.app.services.printer_manager import printer_manager  # noqa: PLC0415
    from backend.app.services.spoolman_pending_config import configured_client  # noqa: PLC0415

    async with (
        spoolman_activity.slot_write("spoolman_slot_tags"),
        _get_ams_assignment_lock(printer_id),
        async_session() as db,
    ):
        state = printer_manager.get_status(printer_id)
        if not getattr(state, "connected", False) or not seen(getattr(state, "raw_data", None)):
            return False  # away, or back and its slots not reported yet
        mode_on = await spoolman_source_changes.mode_on(db)
        # Asked before the slots are read: what they show in the middle of a print is not the answer.
        held = mode_on and await _held(db, printer_id, state)
        if held:
            _wait(printer_id, emptied)
        await db.commit()  # no read transaction is carried into the network reads
        if held or not mode_on:  # the switch of the mode emptied this ledger
            return True
        client = await configured_client()
        if client is None:
            return False
        await _settle(db, printer_id, state, client, None, {}, emptied)
    return True


def running() -> frozenset[asyncio.Task]:
    return frozenset(_tasks)


async def stop() -> None:
    """Shutdown: what is still being judged is cancelled; the next AMS pass or Sync judges it."""
    tasks = list(_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
