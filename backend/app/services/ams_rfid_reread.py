"""Read the AMS spools a printer holds but has not read, before the queue uses it (upstream #3131, G02 C25).

A spool put into the AMS during a print is noticed -- its ``tray_exist_bits`` bit is set -- but its tag is not
read: the AMS cannot move filament mid-print and does not catch up afterwards. Its ``tray_read_done_bits`` bit
stays clear until something asks for a read. With ``queue_reread_unidentified_spools`` on, the printer-queue
pass asks, on an idle printer a waiting job could take, before any job is matched to its slots.

Only the firmware's three masks decide which slots are read (``unread_slots``): present, not read, not being
read. A slot the AMS read and found no tag on is read-done and left alone, so the AMS never moves for a spool it
cannot identify. The read is the slot's Re-read RFID (``ams_refresh_tray`` + ``await_rfid_refresh``) with its
refusals: with filament loaded nothing is tried, and on a direct rack (H3C, P3C) a slot is read only when
``direct_rack_actions`` -- the one reader of what a rack tray takes now -- allows it.

It never holds a job for long: one read is bounded per slot, overall and in slots; a refusal, a timeout, a
disconnect or a print starting ends it, and the queue goes on with the slots as they are.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from backend.app.utils.tray_ids import as_layout, bit_is_set, tray_flag_bit

logger = logging.getLogger(__name__)

SETTING_KEY = "queue_reread_unidentified_spools"
#: The queue row's wait while its printer reads (``queue_wait_reason.WaitCode``); the frontend says it.
WAIT_CODE = "reading_spools"
WAIT_TEXT = "Reading the AMS spools loaded during a print"

# Bounds of one pre-dispatch read: per slot, overall and how many slots.
SLOT_TIMEOUT_SECONDS = 25.0
OVERALL_TIMEOUT_SECONDS = 120.0
MAX_SLOTS = 8
_POLL_SECONDS = 0.5


def _as_int(value: object) -> int | None:
    """A unit or tray id as an int; the printer sends them as strings."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _has(mask: int | None, bit: int) -> bool:
    return mask is not None and bit_is_set(mask, bit)


def _bit(client, ams_id: int, slot: int) -> int | None:
    bit = tray_flag_bit(ams_id, slot, as_layout(client.tray_layout()).ams_type(ams_id))
    return bit if bit is not None and bit >= 0 else None


def unread_slots(client) -> list[tuple[int, int]]:
    """The (ams_id, slot) pairs holding a spool the AMS has not read, in AMS order.

    Present (``tray_exist_bits``), not read (``tray_read_done_bits``) and not being read now
    (``tray_reading_bits``). Nothing when the printer has not reported the masks: without them there is no
    telling an unread slot apart.
    """
    state = client.state
    if state is None or state.tray_exist_bits is None or state.tray_read_done_bits is None:
        return []
    units = (state.raw_data or {}).get("ams")
    if not isinstance(units, list):
        return []
    found: list[tuple[int, int]] = []
    for unit in units:
        if not isinstance(unit, dict):
            continue
        ams_id = _as_int(unit.get("id"))
        if ams_id is None:
            continue
        for tray in unit.get("tray") or []:
            if not isinstance(tray, dict):
                continue
            slot = _as_int(tray.get("id"))
            if slot is None:
                continue
            bit = _bit(client, ams_id, slot)
            if bit is None:
                continue
            if (
                _has(state.tray_exist_bits, bit)
                and not _has(state.tray_read_done_bits, bit)
                and not _has(state.tray_reading_bits, bit)
            ):
                found.append((ams_id, slot))
    return found


def readable_now(client, slots: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The slots the AMS can read now: none with filament loaded; on a direct rack, the trays it allows.

    The same refusals as the slot's Re-read RFID: ``ams_refresh_tray`` refuses a loaded AMS, and the route asks
    ``direct_rack_actions`` for a rack tray (``_refuse_direct_rack_action``).
    """
    layout = as_layout(client.tray_layout())
    if not layout.direct_rack:
        return [] if client.state.tray_now != 255 else list(slots)
    from backend.app.services import direct_rack_actions

    verdicts = direct_rack_actions.actions_of(client)
    readable = []
    for ams_id, slot in slots:
        if not layout.accepts_slot(ams_id, slot):
            continue
        verdict = verdicts.get(layout.global_tray_id(ams_id, slot))
        if verdict is not None and verdict.read_refusal is None:
            readable.append((ams_id, slot))
    return readable


def _slot_emptied(client, ams_id: int, slot: int) -> bool:
    """Whether a slot no longer holds a spool."""
    bit = _bit(client, ams_id, slot)
    return bit is None or not _has(client.state.tray_exist_bits, bit)


def _slot_settled(client, ams_id: int, slot: int) -> bool:
    """Whether a slot is read, or no longer holds a spool, so there is nothing to wait for."""
    if _slot_emptied(client, ams_id, slot):
        return True
    state = client.state
    bit = _bit(client, ams_id, slot)
    return _has(state.tray_read_done_bits, bit) and not _has(state.tray_reading_bits, bit)


@dataclass
class RereadResult:
    """What one pre-dispatch read did, for the log line."""

    read: int = 0
    timed_out: int = 0
    #: Slots whose spool was pulled while they were read: nothing was read, and there is nothing to wait for.
    emptied: int = 0
    #: The slots the printer accepted a read for.
    sent: list[tuple[int, int]] = field(default_factory=list)
    refused: str | None = None
    stopped: str | None = None


async def reread_slots(
    client,
    slots: list[tuple[int, int]],
    *,
    is_printing: Callable[[], bool],
    on_read: Callable[[int, int], None] | None = None,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    slot_timeout: float = SLOT_TIMEOUT_SECONDS,
    overall_timeout: float = OVERALL_TIMEOUT_SECONDS,
) -> RereadResult:
    """Ask the AMS to read ``slots`` one at a time and wait for each to be read.

    Each slot goes as its Re-read RFID button sends it: ``ams_refresh_tray``, then the printer's verdict
    (``await_rfid_refresh``). A refusal stops the read -- the next slot would be refused the same way. Stops too
    when the printer disconnects or starts printing, or when ``overall_timeout`` is up. ``on_read`` is called for
    each slot the AMS read, for its K-profile.
    """
    result = RereadResult()
    deadline = clock() + overall_timeout
    for ams_id, slot in slots[:MAX_SLOTS]:
        if not client.state.connected:
            result.stopped = "printer disconnected"
            break
        if is_printing():
            result.stopped = "printer started printing"
            break
        if clock() >= deadline:
            result.stopped = "out of time"
            break
        ok, message = client.ams_refresh_tray(ams_id, slot)
        if ok:
            ok, message = await client.await_rfid_refresh(ams_id, slot)
        if not ok:
            result.refused = message or "refused"
            break
        result.sent.append((ams_id, slot))
        # Give the AMS a moment to start: right after the command the slot still reads as it did.
        await sleep(_POLL_SECONDS)
        slot_deadline = min(clock() + slot_timeout, deadline)
        while not _slot_settled(client, ams_id, slot):
            if clock() >= slot_deadline or not client.state.connected or is_printing():
                break
            await sleep(_POLL_SECONDS)
        if _slot_emptied(client, ams_id, slot):
            result.emptied += 1
        elif _slot_settled(client, ams_id, slot):
            result.read += 1
            if on_read is not None:
                on_read(ams_id, slot)
        else:
            result.timed_out += 1
    return result


def describe_masks(client) -> str:
    """The three masks and ``tray_now`` for the log line."""
    state = client.state

    def _hex(mask: int | None) -> str:
        return "-" if mask is None else f"{mask:x}"

    return (
        f"exist={_hex(state.tray_exist_bits)} read_done={_hex(state.tray_read_done_bits)} "
        f"reading={_hex(state.tray_reading_bits)} tray_now={state.tray_now}"
    )
