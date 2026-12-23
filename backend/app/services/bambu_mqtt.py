"""Bambu Lab MQTT communication service.

IMPORTANT: Always use qos=1 for all MQTT publish calls!
The printer ignores qos=0 messages when busy broadcasting status updates.
Using qos=1 ensures the printer acknowledges and processes our commands immediately.
This was discovered when K-profile requests with qos=0 took 20-30 seconds,
but with qos=1 they respond instantly.
"""

import asyncio
import json
import logging
import math
import os
import re
import ssl
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import wraps
from itertools import count
from uuid import uuid4

import paho.mqtt.client as mqtt

from backend.app.services.hms_actions import HMSAction, get_actions_for_error_code
from backend.app.services.printer_feed_snapshot import FeedTelemetry, snapshot_from_state
from backend.app.services.slot_filament_weight import FilamentWeight, model_takes_weight, slot_takes_weight
from backend.app.utils.ams_drying import ACTIVE_DRY_STATUSES, DRY_COUNTDOWN_STALL_SECONDS
from backend.app.utils.ams_slot_colors import CTYPE_SINGLE
from backend.app.utils.direct_rack import (
    _ANY_FLOW_VOLUME_TYPES,
    _FLOW_BY_VOLUME_TYPE,
    NO_RACK,
    RackState,
    build_rack_state,
    dry_zone_slots,
    dryable_zone,
    filament_setting_ids,
    project_file_entry,
)
from backend.app.utils.filename import subtask_name_from_remote_filename
from backend.app.utils.mixed_filaments import pad_command_mapping
from backend.app.utils.paho_teardown import retire_paho_client
from backend.app.utils.printer_models import is_dual_nozzle_model, progress_includes_start_sequence
from backend.app.utils.timelapse import task_cfg
from backend.app.utils.tray_ids import (
    A2L_LITE_GLOBAL_BASE,
    A2L_LITE_NORMALIZED_AMS_ID,
    A2L_LITE_PHYSICAL_AMS_ID,
    AMS_HT_FIRST_ID,
    EXTERNAL_AMS_ID,
    EXTERNAL_DEPUTY_ID,
    EXTERNAL_MAIN_ID,
    AmsType,
    TrayLayout,
    ams_exist_bit,
    ams_ht_from_flat_mapping,
    ams_type_of,
    as_int,
    direct_rack_type_from_holder,
    external_tray_id,
    filam_bak_members,
    global_tray_id,
    is_ams_ht_id,
    is_zmulti,
    legacy_tray_index,
    local_slot,
    normalize_am_unit_id,
    parse_mask,
    regular_slot_key,
    split_wire_slot,
    stamp_ams_type,
    tray_flag_bit,
    unit_type,
    wire_local_slot,
    wire_parts,
)
from backend.app.utils.tray_split import terminal_snapshot_fields
from backend.app.utils.usage_attribution import UNKNOWN_FEED


def _routing_locked(method):
    """Serialize telemetry revisions with the final synchronous print handoff."""

    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._routing_lock:
            return method(self, *args, **kwargs)

    return locked


_connection_generations = count(1)

logger = logging.getLogger(__name__)

# Tray reports held for a joined print's seed; only changes are kept. Past the bound the
# oldest go, and the replay says the feed was unknown from the first one lost (F-R4).
_JOURNAL_PENDING_LIMIT = 64

#: Default of ``_journal_fact``'s ``ids``: name the fact with the reel of its moment.
_UNNAMED = object()


@dataclass(frozen=True, slots=True)
class ReplayFact:
    """One journal fact of a restart seed's replay, named when the replay ran (post-rebuild F3).

    ``kind`` is ``tray_change``, ``tail_start``, ``feed_return`` or ``held_assignment``; ``ids``
    the ``(spool_id, spoolman_spool_id)`` it names — or None when the seed was given no binding
    snapshot, and the reel is then read under the journal lock when the batch is written.
    """

    kind: str
    tray: int
    layer: int
    after_gap: bool
    ids: tuple | None


@dataclass(frozen=True, slots=True)
class ReplayBatch:
    """A replay's facts in arrival order, for the print (journal generation, subtask) it ran for.

    ``bindings_stamp`` — opaque here: the smallest stamp the writers gave the bindings its
    ``ids`` were read from (the seed's snapshot, each held change), or None when one of them
    gave none. The journal compares it before it writes a number read that long ago.
    """

    generation: int
    subtask_id: str | None
    facts: tuple[ReplayFact, ...]
    bindings_stamp: int | None = None


def _smallest_stamp(stamps: list) -> int | None:
    """The stamp a batch carries: None when a source gave none (or there was no source)."""
    if not stamps or any(stamp is None for stamp in stamps):
        return None
    return min(stamps)


def _install_paho_suback_guard() -> None:
    """Guard paho's SUBACK handler against malformed (sub-2-byte) packets.

    A Bambu printer's broker occasionally delivers a truncated SUBACK whose
    body is shorter than the 2-byte packet identifier. paho-mqtt's
    ``_handle_suback`` then builds a ``struct`` format with a negative count
    (``f"!H{len-2}s"`` → ``"!H-1s"``) and ``struct.unpack`` raises
    ``struct.error: bad char in struct format`` on paho's network thread —
    killing that thread until BamDude's stale-connection watchdog reconnects
    ~70 s later. This wrapper drops the malformed SUBACK instead (equivalent
    to "no SUBACK arrived", which the subscribe path already tolerates) so
    the paho loop thread survives. Idempotent; best-effort — a paho API
    change just leaves the original behaviour in place.
    """
    try:
        original = mqtt.Client._handle_suback
    except AttributeError:
        return
    if getattr(original, "_bamdude_guarded", False):
        return

    def _guarded_handle_suback(self):  # type: ignore[no-untyped-def]
        packet = self._in_packet.get("packet", b"")
        if len(packet) < 2:
            logger.warning(
                "Dropping malformed SUBACK (%d-byte body, need >=2) — paho would "
                "otherwise crash its network thread on this packet",
                len(packet),
            )
            return None
        return original(self)

    _guarded_handle_suback._bamdude_guarded = True  # type: ignore[attr-defined]
    mqtt.Client._handle_suback = _guarded_handle_suback


def _install_paho_publish_guard() -> None:
    """Guard paho's PUBLISH handler against malformed (truncated) packets.

    The PUBLISH counterpart of :func:`_install_paho_suback_guard`. A Bambu
    printer's broker occasionally delivers a truncated PUBLISH whose declared
    topic length exceeds the bytes actually present. paho-mqtt's
    ``_handle_publish`` then builds a ``struct`` format with a negative count
    (``f"!{slen}s{len-slen}s"`` → ``"!120s-40s"``) and ``struct.unpack`` raises
    ``struct.error: bad char in struct format`` on paho's network thread —
    killing that thread until BamDude's stale-connection watchdog reconnects
    ~70 s later. This wrapper drops the malformed PUBLISH instead (the printer
    re-pushes its state within seconds) so the paho loop thread survives.
    Idempotent; best-effort — a paho API change just leaves the original
    behaviour in place.
    """
    try:
        original = mqtt.Client._handle_publish
    except AttributeError:
        return
    if getattr(original, "_bamdude_guarded", False):
        return

    def _guarded_handle_publish(self):  # type: ignore[no-untyped-def]
        packet = self._in_packet.get("packet", b"")
        # paho reads a 2-byte topic length, then unpacks slen topic bytes plus
        # the remainder. Either field going negative crashes struct.unpack.
        if len(packet) < 2:
            logger.warning(
                "Dropping malformed PUBLISH (%d-byte body, need >=2) — paho would "
                "otherwise crash its network thread on this packet",
                len(packet),
            )
            return None
        slen = (packet[0] << 8) | packet[1]
        if slen > len(packet) - 2:
            logger.warning(
                "Dropping malformed PUBLISH (topic len %d > %d remaining bytes) — "
                "paho would otherwise crash its network thread on this packet",
                slen,
                len(packet) - 2,
            )
            return None
        return original(self)

    _guarded_handle_publish._bamdude_guarded = True  # type: ignore[attr-defined]
    mqtt.Client._handle_publish = _guarded_handle_publish


_install_paho_suback_guard()
_install_paho_publish_guard()

# AMS module name prefixes used in get_version responses.
# The numeric suffix after '/' is the AMS unit ID as reported in push_status.
#   "ams/<id>"  – original AMS (X1C, X1E, P1S, …)
#   "n3f/<id>"  – AMS 2 Pro (H2D Pro and similar)
#   "n3s/<id>"  – AMS HT (H2D Pro and similar; IDs typically start at 128)
#   "ams_f1/<id>" – AMS Lite (A1 / A1 mini as unit 0; the A2L names it 16,
#                   which is filed under the normalised unit — upstream 5eae04359)
_AMS_MODULE_PREFIXES = ("ams/", "n3f/", "n3s/", "ams_f1/")

# The band of ``sequence_id`` values that means "this reply is to something WE
# sent". BS carves out the same one (``DevUtil.h``: ``STUDIO_START_SEQ_ID``
# 20000, ``STUDIO_END_SEQ_ID`` 30000) and tests membership with
# ``is_studio_cmd`` before acting on any reply — the topic is shared with the
# printer's own screen, the Bambu app and the cloud, so an untested reply is
# somebody else's command.
#
# We counted from 0, which is inside nobody's range and outside our own: a reply
# with ``sequence_id`` 5 could equally be ours or the screen's. ``project_file``
# pins "20000", which is exactly ``STUDIO_START_SEQ_ID`` — the band is that pin
# generalised.
#
# ⚠️ The band says "a studio-style sender", never "BamDude": slicers count up
# from the same 20000 (measured: Orca 20000 then 20001, Studio 20009/20010), so
# our own ``project_file`` is recognised by the job it carried, not by its
# sequence id — see ``BambuMQTTClient._project_file_key`` (upstream 89ea3376).
# 20000 itself stays reserved for the pin: the counter starts there and every
# command pre-increments.
#
# ⚠️ BS does NOT wrap — ``m_sequence_id`` is a static int incremented forever,
# so after 10 000 commands its own replies stop passing ``is_studio_cmd``. That
# is survivable in a desktop session and certain to happen in a server that
# stays up for weeks, so we wrap instead of copying it.
STUDIO_SEQ_START = 20000
STUDIO_SEQ_END = 30000

# BS ``DeviceManager.hpp``: the ``option`` bitmask on ``print_option`` has
# exactly one bit defined, and ``PRINT_OP_MAX`` follows it immediately.
PRINT_OP_AUTO_RECOVERY = 0

# gcode_state values that mean the printer is not idle and must not be handed a
# new start-print (#2598). Firmware rejects a project_file while busy with
# 0500_4004 "Device is busy and cannot start a new task", and on some models
# (A1 mini reported) that error cancels the RUNNING job. IDLE / FINISH / FAILED
# are valid start targets and are deliberately excluded. Mirrors
# printer_manager.ACTIVE_PRINT_STATES / print_scheduler._ACTIVE_PRINT_STATES /
# background_dispatch._ACTIVE_PRINT_STATES.
_ACTIVE_PRINT_STATES = frozenset({"PREPARE", "SLICING", "RUNNING", "PAUSE"})
# ``upgrade_state.status`` values of a firmware upgrade in progress (BS ``is_in_upgrading``;
# the same set the AMS firmware switch refuses on, ``routes/ams_settings``).
UPGRADING_STATUSES = frozenset({"DOWNLOADING", "FLASHING", "UPGRADE_REQUEST", "PRE_FLASH_START", "PRE_FLASH_SUCCESS"})


# ── paho's outgoing retry queue: the only two places we touch it ─────────────
# We publish with ``qos=1``, which is a promise — *at least once* — and paho
# keeps that promise by holding the message in ``Client._out_messages`` and
# re-sending it until the broker returns a PUBACK. The broker here is the
# printer's own firmware, and it loses PUBACKs (see the
# ``max_inflight_messages_set`` note below, #1164).
#
# ⚠️ An unacknowledged packet is NOT a lost one. Measured 2026-08-16: a plate
# sweep published at 02:06 executed on the printer, its receipt went missing,
# and paho re-delivered it at 16:42 — eleven hours into another print, which it
# swept off the bed. paho cannot tell "never arrived" from "arrived, receipt
# lost"; from the transport's side those are one case.
#
# ⚠️ There is no public API for this, and that is not an oversight: MQTT has no
# "withdraw", and QoS 1 exists to promise the opposite, so a public cancel
# would be a method for breaking the guarantee the API is for. Hence private
# state — kept behind these two functions so there is one place to fix when
# paho moves it, and pinned by a canary test.


def _drain_outgoing(client: object) -> int:
    """Forget every message paho is still trying to deliver. Returns the count."""
    pending = getattr(client, "_out_messages", None)
    if not isinstance(pending, dict) or not pending:
        return 0
    count = len(pending)
    pending.clear()
    return count


def _drop_queued_message(client: object, mid: int) -> bool:
    """Withdraw one message from the retry queue.

    ``False`` when it was already gone, which is the normal case: the PUBACK
    usually beats the printer's own acknowledgement.
    """
    pending = getattr(client, "_out_messages", None)
    if not isinstance(pending, dict):
        return False
    return pending.pop(mid, None) is not None


# ── A2L "AMS Lite" unit-id normalisation (upstream a2l-am-unit-16) ───────────
# The A2L reports its 4-slot AMS Lite as physical unit **id 16**, but the
# firmware is internally inconsistent about it:
#   - its tray bitmasks (tray_exist_bits etc.) sit at **bit base 24**, i.e. the
#     position for id 6 (6*4), NOT id 16 (which would be bit 64);
#   - it reports ``tray_now`` as a **local** 0-3 slot, not a global id;
#   - ``ams_mapping2`` and per-unit commands use the **physical** id 16.
# So we normalise 16 → 6 at the MQTT ingest boundary. Global tray ids then land
# at 24-27, which every ``ams_id*4+slot`` consumer handles unchanged, collides
# with nothing (regular AMS 0-15, AMS-HT 128-135, external 254/255) and passes
# the ``ams_id <= 7`` DB constraint. We translate 6 → 16 (and the local slot)
# back to the physical form ONLY on the outbound wire.
# The constants and ``normalize_am_unit_id`` live in ``utils/tray_ids`` (the one
# home of tray numbering); they are imported above under their old names.


#: Consecutive disconnects-just-after-subscribing before the request topic is
#: written off for a printer. Two, because one is indistinguishable from the
#: network dropping at the wrong moment — and the verdict lasts until restart.
_REQUEST_TOPIC_STRIKES = 2


def is_successful_project_file(print_data: object) -> bool:
    """Whether a ``print`` envelope is a dispatch worth remembering.

    The report topic carries the printer's echo of a ``project_file`` command,
    and that echo is how a slicer-launched print is seen at all on a printer
    whose request topic cannot be held open. It carries refusals in the same
    shape, though.

    ⚠️ A refused dispatch starts no print, so a mapping captured from one would
    sit there waiting to be attributed to whatever runs next — a print it has
    nothing to do with.

    ⚠️ Missing ``result`` is success, not failure: the slicer's own send, as it
    arrives on the request topic, has no result field at all.

    ⚠️ Compared without case: an X1 echoes ``"success"``, an H2S ``"SUCCESS"``
    (upstream 5dd7bd21), and BambuStudio lower-cases the result before it
    compares. Compared as-is, every H2S echo read as a refusal.
    """
    return (
        isinstance(print_data, dict)
        and print_data.get("command") == "project_file"
        and str(print_data.get("result", "success")).lower() == "success"
    )


def _packet_layer(print_data: object) -> int | None:
    """The layer a ``print`` payload itself reports, or None when it carries none."""
    if not isinstance(print_data, dict) or "layer_num" not in print_data:
        return None
    try:
        return int(print_data["layer_num"])
    except (TypeError, ValueError):
        return None


def is_printer_status_frame(print_data: object) -> bool:
    """Whether a ``print`` payload is the printer reporting its OWN state.

    The printer echoes a command's fields back in its acknowledgement, on the
    same report topic and in the same envelope as a status push. A
    ``project_file`` ack therefore carries what the SENDER put on the wire — the
    per-job ``cfg`` storage bit and the per-job ``timelapse`` request — and read
    as telemetry that is our own request coming back as the device's
    configuration (upstream #3040). Only ``push_status``, and the firmware that
    omits ``command`` on a status frame, describes the printer.

    ⚠️ Not a blanket "ignore acks": the Printer / AMS Settings echoes of a
    ``print_option`` command are read deliberately as the confirmation of a set.
    This gates the fields a command can carry as a REQUEST that differs from the
    state — ``cfg`` and ``timelapse``.
    """
    if not isinstance(print_data, dict):
        return False
    command = print_data.get("command")
    return command is None or command == "push_status"


def _ams_address_key(entry: dict) -> tuple[int, str]:
    """Match and order MQTT unit and tray IDs regardless of their wire type."""
    raw = entry.get("id")
    try:
        return int(raw), ""
    except (TypeError, ValueError):
        return 1 << 30, str(raw)


def wire_tray_color(tray_color: str | None) -> str:
    """Normalise a colour to the form AMS firmware actually parses: UPPERCASE hex.

    P1S firmware 01.10.00.00 parses every lowercase hex letter in ``tray_color``
    as a zero, and does it silently: the command response echoes the value that
    was sent and reports ``result: "success"``, so only the next AMS push shows
    what was really stored (upstream #2987, a spool's lowercase ``rgba`` sent
    verbatim):

        sent 09ff00ff  ->  AMS reports 09000000
        sent ff5100ff  ->  AMS reports 00510000
        sent 090000FF  ->  AMS reports 090000FF

    Not cosmetic: the auto-unlink sweep compares the tray against its assigned
    spool, so the slot we just wrote no longer matched and the assignment was
    deleted seconds after it was made — and Configure Slot, which seeds itself
    from the tray, wrote the mangled colour back. BambuStudio formats the colour
    with ``%02X``.

    Applied at the one place the command is built, not in each caller: a caller
    that forgets is exactly how this arrived. A leading ``#`` is stripped (the
    wire carries bare hex) and a blank stays blank — nothing is padded, widened
    or given an invented alpha.
    """
    return (tray_color or "").strip().lstrip("#").upper()


def _fts_global_slot(value: object) -> int:
    """Decode a FilaSwitch ``in`` item into our canonical global tray id.

    The wire is ``ams_id << 8 | slot_id``, not the global id used by the rest
    of BamDude.  ``-1`` is empty; malformed values deliberately become the same
    non-displayable sentinel rather than pointing a badge at a random tray.
    """
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return -1
    split = split_wire_slot(value)
    if split is None:
        return -1
    ams_id, slot_id = normalize_am_unit_id(split[0]), split[1]
    if 128 <= ams_id <= 143:
        return ams_id if slot_id == 0 else -1
    if 0 <= ams_id < 16 and 0 <= slot_id <= 3:
        return global_tray_id(ams_id, slot_id)
    return -1


def _fts_out_extruder(value: object) -> int:
    """Normalise the FTS output sentinel (0xE) and malformed values to -1."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1) else -1


def _fts_int(value: object, previous: int) -> int:
    """Accept an explicitly supplied numeric status field, else preserve delta state."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return previous


def _rack_reaches(layout: TrayLayout, tray: int) -> bool:
    """Whether a direct rack has tray ``tray``: an input of its PrintTools, or a slot of a unit it lists."""
    if layout.is_external(tray):
        return layout.external_in_rack(tray)
    unit, slot = layout.slot_key(tray)
    return any(uid == unit for uid, _ in layout.units) and layout.accepts_slot(unit, slot)


def _nozzle_pos_fields(nozzle_pos: object, nozzle_sn: object) -> dict:
    """``nozzle_pos`` / ``nozzle_sn`` of a K-profile write, as Studio adds them: only for a known hotend (``>= 0``)."""
    pos = as_int(nozzle_pos)
    if pos is None or pos < 0:
        return {}
    return {"nozzle_pos": pos, "nozzle_sn": str(nozzle_sn or "")}


def _kprofile_entry(
    *,
    filament_id: str,
    name: str,
    k_value: str,
    n_coef: str | None,
    nozzle_diameter: str,
    nozzle_id: str,
    extruder_id: int,
    setting_id: str | None,
    new: bool,
    cali_idx: int,
    nozzle_pos: object = None,
    nozzle_sn: object = None,
) -> dict:
    """One ``extrusion_cali_set`` row of a K-profile written by hand (Settings, restore).

    Studio's ``command_set_pa_calibration`` as ``CaliHistoryDialog`` drives it: ``ams_id``
    / ``slot_id`` 0 / 0 (``PACalibResult``'s defaults), ``cali_idx`` only when it names a
    row, ``n_coef`` the row's own (a new one 0.0), ``setting_id`` the preset's.

    Two deliberate differences, both measured:

    - ``tray_id`` is 0, not Studio's -1 for a history row. The X1C validates the field
      and answers result:"fail" reason:"invalid tray_id" — while applying the write
      anyway — so with -1 the acknowledgement could not be gated on. The H2D ignores
      the value. Measured upstream on both printer classes: -1 fails, 0 succeeds.
    - A new row whose caller resolved no preset gets a generated ``PF`` id (upstream:
      the printer needs one); Studio offers no filament without a preset for the printer.
    """
    if not setting_id and new:
        import random

        setting_id = f"PF{random.randint(10000000000000000, 99999999999999999)}"
    return {
        "ams_id": 0,
        **({"cali_idx": cali_idx} if cali_idx is not None and cali_idx >= 0 else {}),
        "extruder_id": extruder_id,
        "filament_id": filament_id,
        "k_value": k_value,
        "n_coef": n_coef or "0.000000",
        "name": name,
        "nozzle_diameter": nozzle_diameter,
        "nozzle_id": nozzle_id,
        "setting_id": setting_id or "",
        "slot_id": 0,
        "tray_id": 0,
        **_nozzle_pos_fields(nozzle_pos, nozzle_sn),
    }


def find_raw_ams_unit(raw_data: dict | None, ams_id: int) -> dict | None:
    """The unit dict of ``ams_id`` in a status payload (``raw_data["ams"]``), else None."""
    for unit in (raw_data or {}).get("ams") or []:
        if isinstance(unit, dict) and as_int(unit.get("id")) == ams_id:
            return unit
    return None


def change_filament_wire_ids(tray_id: int) -> tuple[int, int, int]:
    """``(ams_id, slot_id, target)`` of a LOAD ``ams_change_filament`` for an AMS tray.

    As BambuStudio builds them (``MachineObject::command_ams_change_filament``,
    DeviceManager.cpp): a unit id below 16 is addressed by unit and local slot
    with the global tray ``ams_id * 4 + slot`` as ``target``; for any other
    unit the ``target`` is the unit id itself. That covers an AMS-HT — one
    tray, numbered by its unit id 128-135, slot 0 — and the A2L AMS-Lite, whose
    physical unit id is 16 (upstream 5a9415e2e).

    The A2L ``target`` of 16 is read from BambuStudio's source, not captured
    off an A2L; it replaces 64-67, which had no source at all. The
    ``extrusion_cali`` ``tray_id`` that ``a2l_lite_wire_ids`` also returns is a
    different value and is not decided here.
    """
    if is_ams_ht_id(tray_id):
        return tray_id, 0, tray_id
    ams_id, slot = regular_slot_key(tray_id)
    if (a2l := a2l_lite_wire_ids(ams_id, tray_id)) is not None:
        return a2l[0], a2l[1], a2l[0]
    return ams_id, slot, tray_id


def a2l_lite_wire_ids(ams_id: int, tray_id: int) -> tuple[int, int, int] | None:
    """Translate a normalised A2L slot back to the physical wire form.

    Returns ``(wire_ams_id, wire_slot_id, wire_global_tray)`` for the AMS-Lite
    (normalised id 6), else ``None`` for every other unit.

    CONFIRMED from the firmware's own ``ams_mapping2`` (``{ams_id:16,
    slot_id:0-3}``): the wire uses the physical unit id 16 with a **local** 0-3
    slot. NOT yet confirmed by capture: the physical **global** tray value some
    commands put on the wire (load ``target``, extrusion_cali ``tray_id``) — we
    extrapolate it as ``16*4+slot`` = 64-67 to stay consistent with the physical
    unit id. This is the single unverified encoding, and it lives only here.
    """
    if ams_id != A2L_LITE_NORMALIZED_AMS_ID:
        return None
    local_slot = tray_id % 4
    return (
        A2L_LITE_PHYSICAL_AMS_ID,
        local_slot,
        A2L_LITE_PHYSICAL_AMS_ID * 4 + local_slot,
    )


def resolve_external_spools_in_mapping(
    ams_mapping: object, ams_mapping2: object, is_dual_nozzle: bool, layout: TrayLayout | None = None
) -> object:
    """Put the external holder back into a captured flat ``ams_mapping`` (upstream 37502719b, #3166).

    The firmware rejects 254/255 in the flat list, so BambuStudio and our own
    ``start_print`` both write an external holder there as ``-1`` and carry the
    real target only in ``ams_mapping2`` as ``{ams_id: 254|255, slot_id: 0}``.
    Captured flat, a two-holder machine (X2D, H2D) can no longer say WHICH
    holder — and "254 first" charged the left holder's spool for a print fed
    from the right one, in both inventory backends.

    Each ``-1`` whose ``ams_mapping2`` entry names an external holder becomes
    the global tray the rest of BamDude uses: the ``ams_id`` itself on a
    dual-nozzle printer (254 = left / deputy, 255 = right / main), 254 on a
    single-nozzle one, whose only holder the wire always calls 255 — the exact
    inverse of what ``start_print`` sends. ``{255, 255}`` is the unmapped marker
    and stays ``-1``. Every other entry is left exactly as captured, and without
    a usable ``ams_mapping2`` the input is returned unchanged: a ``-1`` that
    remains is still read downstream as "the external holder".

    A direct-connected rack (``layout.direct_rack``, H3C / P3C) has one input
    per PrintTool, each its own id: a ``-1`` naming one of them is that very id
    — 255 is PrintTool 1's input, never folded to 254 (which would charge
    PrintTool 2's spool). Its flat 247-253 arrive raw and pass as they are.
    """
    if not isinstance(ams_mapping, list) or not isinstance(ams_mapping2, list):
        return ams_mapping
    if len(ams_mapping2) != len(ams_mapping):
        return ams_mapping
    rack = layout if isinstance(layout, TrayLayout) and layout.direct_rack else None
    resolved = list(ams_mapping)
    for i, (flat, detail) in enumerate(zip(ams_mapping, ams_mapping2, strict=True)):
        if flat != -1 or isinstance(flat, bool) or not isinstance(detail, dict):
            continue
        ams_id = detail.get("ams_id")
        if isinstance(ams_id, bool) or not isinstance(ams_id, int) or detail.get("slot_id") == 255:
            continue
        if rack is not None:
            if rack.is_external(ams_id):
                resolved[i] = ams_id
            continue
        if ams_id not in (254, 255):
            continue
        resolved[i] = ams_id if is_dual_nozzle else 254
    return resolved


def resolve_lite_trays_in_mapping(ams_mapping: object, ams_mapping2: object) -> object:
    """Give an A2L AMS-Lite tray of a captured flat ``ams_mapping`` its global id (upstream be0ad787b).

    A ``project_file`` names a Lite tray as its LOCAL slot 0-3 in the flat list and as
    ``{ams_id: 16, slot_id: n}`` in ``ams_mapping2`` -- the form ``start_print`` sends, measured against the
    firmware's own mapping. Everything that reads a captured mapping reads global trays, where the Lite is
    24-27 (``A2L_LITE_GLOBAL_BASE``); kept flat, Lite slot 2 read as tray 1 of AMS 0.

    Only that measured form is rewritten: the entry's ``ams_mapping2`` names unit 16 with a slot 0-3 AND the
    flat value is that very slot. Every other entry is left exactly as captured, and a mapping with no such
    entry is returned as the same object.
    """
    if not isinstance(ams_mapping, list) or not isinstance(ams_mapping2, list):
        return ams_mapping
    if len(ams_mapping2) != len(ams_mapping):
        return ams_mapping
    resolved = None
    for i, (flat, detail) in enumerate(zip(ams_mapping, ams_mapping2, strict=True)):
        if not isinstance(detail, dict) or isinstance(flat, bool) or not isinstance(flat, int):
            continue
        ams_id, slot = detail.get("ams_id"), detail.get("slot_id")
        if isinstance(ams_id, bool) or ams_id != A2L_LITE_PHYSICAL_AMS_ID:
            continue
        if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot <= 3 or flat != slot:
            continue
        if resolved is None:
            resolved = list(ams_mapping)
        resolved[i] = A2L_LITE_GLOBAL_BASE + slot
    return ams_mapping if resolved is None else resolved


def _direct_rack_nozzle_fields(entry: dict) -> dict:
    """``addr_id``, the hotend's own temperature and ``bind_ams`` of a ``device.nozzle.info`` entry.

    Studio (``DevNozzleSystem``): ``addr_id`` is the dock; ``temp`` splits as
    the extruder's does; ``stat`` bits 3-4 are the rack temperature status (0
    idle, 1 heating, 2 keeping, 3 cooling) on a direct rack. Absent fields stay
    None, so an H2C / H2D entry gains nothing it did not report.
    """
    raw_temp = as_int(entry.get("temp"))
    stat = as_int(entry.get("stat"))
    bind = entry.get("bind_ams")
    return {
        "addr_id": as_int(entry.get("addr_id")),
        # The hotend's own slot now, raw ``(ams_id << 8) | slot`` (low byte 0xFF:
        # nothing) — ``utils/direct_rack`` reads it for the bound slot and the
        # feed block, as Studio's ``m_slot_now``.
        "snow": as_int(entry.get("snow")),
        "current_temp": float(raw_temp & 0xFFFF) if raw_temp is not None and raw_temp >= 0 else None,
        "target_temp": float((raw_temp >> 16) & 0xFFFF) if raw_temp is not None and raw_temp >= 0 else None,
        "temp_status": (stat >> 3) & 0x3 if stat is not None and "addr_id" in entry else None,
        "bind_ams": [u for u in (as_int(v) for v in bind) if u is not None] if isinstance(bind, list) else None,
    }


def decode_filam_bak_groups(
    value: object, ams_type_by_unit: dict[int, AmsType] | None = None
) -> list[list[int]] | None:
    """Decode firmware ``filam_bak`` masks into global tray ids (``tray_ids.filam_bak_members``).

    ``None`` means the field was unusable or absent and callers must preserve
    their last known value. An explicit empty list is meaningful: the printer
    has reported that this extruder currently has no backup group.
    ``ams_type_by_unit`` (the printer's units) lets an AMS 3H's bits 28-36 count.
    """
    if not isinstance(value, list):
        return None

    groups: list[list[int]] = []
    for raw_mask in value:
        if isinstance(raw_mask, bool):
            continue
        try:
            mask = int(raw_mask, 0) if isinstance(raw_mask, str) else int(raw_mask)
        except (TypeError, ValueError):
            continue
        if mask < 0:
            continue

        members = filam_bak_members(mask, ams_type_by_unit)
        if members:
            groups.append(members)
    return groups


# --- H2C nozzle-rack dispatch mapping ---------------------------------------
#
# Physical nozzle IDs the H2C reports for its six rack slots, verified on
# hardware upstream (#2800). They sit well clear of the fixed hotend's own
# physical ID, so a rack position is never mistakable for the nozzle on the
# other carriage.
#
# ⚠️ Extruder indices are a DIFFERENT NAMESPACE from these wire IDs. The fixed
# hotend is extruder 1 and physical ID 1; the rack carriage is extruder 0, but
# on the wire it is whichever dock (16-21) is live, never 0. Nothing below may
# pass an extruder index to the wire untranslated; doing exactly that is what
# the upstream #2800 bug was.
# AMS ``dry_status`` phases in which a reported ``dry_time`` of 0 is NOT the end
# of a cycle — shared with the AMS temperature alarm, so it lives in the leaf
# ``utils/ams_drying`` (why it is not BS's ``AmsIsDrying()`` is written there).
_ACTIVE_DRY_STATUSES = ACTIVE_DRY_STATUSES

# A cycle whose countdown reads 0 on the first report after the printer was out
# of sight ended while nobody watched (upstream #3662). It finished when its
# countdown could have run out in that time, with this many minutes of slack for
# the report interval; otherwise it was cut off, by a power loss most likely.
_UNSEEN_DRY_END_SLACK_MINUTES = 2

_RACK_NOZZLE_IDS = frozenset(range(16, 22))

# BambuStudio dispatches a fixed-length nozzle_mapping on rack models: one
# physical nozzle ID per filament slot, -1 for slots the plate does not print.
_RACK_WIRE_SLOTS = 32

# The two carriages, as MQTT extruder indices — the form the queue stores
# (``extract_slot_extruders_from_3mf`` already translates the slicer's numbering
# through the file's ``physical_extruder_map``, [1, 0] on every H2).
#
# The rack is extruder 0, the fixed hotend extruder 1. Three sources agree:
#
#   - BambuStudio (``DevNozzleSystem`` / ``DevMappingNozzle``): rack nozzles sit
#     on the right extruder, MAIN = 0; rack control checks MAIN's nozzle; the
#     nozzle being swapped in maps to MAIN; docks display as "R1".."R6". The H2C
#     preset gives the slicer's right extruder six nozzles and its left one.
#   - upstream's measurement on an H2C (``45dc139c``, 2026-08-14):
#     ``ams_extruder_map {'0': 1, '1': 0, '2': 0}``, and BambuStudio's own
#     dispatch sent extruder 1's filament to nozzle 1 and extruder 0's to rack
#     positions 16 and 18 — a print that completed;
#   - the fixed hotend's wire ID is 1, and physical nozzle id N sits on
#     extruder N.
#
# ⚠️ These stood the other way round here until 2026-09-26, which dispatched a
# two-nozzle plate to the carriage that had not been levelled — its first
# layer in mid-air — and named a dock for a fixed-only plate. That value came
# from the #2800 A/B ([17, -1, -1, 1] printed in mid-air, [1, -1, -1, 17]
# printed correctly): the A/B measured which WIRE worked, and the indices were
# only inferred from it by pairing it with what the then-buggy 3MF reader
# produced. The wire result stands; the inference did not. An earlier audit
# here mislabelled upstream's correction and never took it.
_FIXED_EXTRUDER_ID = 1
_RACK_EXTRUDER_ID = 0

# The fixed hotend's wire ID. Native BambuStudio captures of a mixed plate:
# [1, 17, ...], and [17, 1, ...] once the filament slot order is swapped, so the
# fixed side is 1 whichever slot it lands in. The #2800 A/B's [0, -1, -1, 17]
# was rejected by the printer outright.
_FIXED_NOZZLE_ID = 1


def resolve_rack_nozzle_mapping(
    slot_extruders: list[int],
    rack_nozzle_id: int | None,
) -> list[int] | None:
    """Expand a per-slot extruder mapping into an H2C physical nozzle_mapping.

    ``slot_extruders`` is the compact form derived from the 3MF: MQTT extruder
    index per filament slot (index 0 = slot 1), -1 for a slot the plate does not
    print. ``rack_nozzle_id`` is the rack position the printer reports as live.

    Returns a ``_RACK_WIRE_SLOTS``-long list of physical nozzle IDs, or None
    when the mapping cannot be resolved with confidence — in which case the
    caller omits the field entirely and the firmware falls back to its own
    nozzle pick, exactly as it did before this translation existed.

    ⚠️ **Omitting is deliberately the failure mode.** A *wrong* physical ID
    makes the printer level with one nozzle and print with another several
    millimetres off the bed, which is far worse than letting the firmware
    choose.

    Returns None specifically when:

    - a slot needs the rack but the printer has not reported a live rack
      position (mid-swap, or a stale connection);
    - no slot needs the rack at all. BambuStudio omits nozzle_mapping entirely
      for a plate sliced for the fixed hotend only, so this matches it rather
      than naming a nozzle it does not have to name;
    - a slot names a carriage that is neither of the two an H2C has, which means
      the file was mapped for a machine this translation does not model;
    - the plate needs more slots than the wire format carries;
    - the input is not a list of whole numbers.

    Total by construction: it raises nothing, because the only caller is
    building an MQTT print command with no exception handler above it and the
    queue item has already been committed as ``printing`` by then. An
    unparseable input has to degrade to "let the firmware pick", not to a job
    wedged in a state no print will ever leave.
    """
    if not isinstance(slot_extruders, list) or not slot_extruders:
        return None
    if len(slot_extruders) > _RACK_WIRE_SLOTS:
        return None
    if not isinstance(rack_nozzle_id, int) or isinstance(rack_nozzle_id, bool):
        return None
    if rack_nozzle_id not in _RACK_NOZZLE_IDS:
        return None

    # Normalise first so the checks below, and the values that reach the wire,
    # are known ints. bool is an int subclass and would otherwise serialise as
    # a JSON `true`; None means "slot not printed" and is folded into -1.
    normalised: list[int] = []
    for extruder in slot_extruders:
        if extruder is None:
            normalised.append(-1)
        elif isinstance(extruder, int) and not isinstance(extruder, bool):
            normalised.append(extruder)
        else:
            return None

    if _RACK_EXTRUDER_ID not in normalised:
        return None

    wire = [-1] * _RACK_WIRE_SLOTS
    for index, extruder in enumerate(normalised):
        if extruder < 0:
            continue
        if extruder == _RACK_EXTRUDER_ID:
            wire[index] = rack_nozzle_id
        elif extruder == _FIXED_EXTRUDER_ID:
            wire[index] = _FIXED_NOZZLE_ID
        else:
            # An H2C has these two carriages and no others. A third index is a
            # file mapped for something else, and forwarding it raw would name
            # a physical nozzle by an index that does not identify one.
            return None
    return wire


# A rack position as the operator counts it (and as the printer card and
# BambuStudio both label it, "R1".."R6") is 1-based; the dock's physical nozzle
# id is 15 higher. Measured by upstream on an H2C (3954d3a7, 2026-08-14): a
# plate dispatched picking R1 and R2 sent 16 and 17, the same plate picking R1
# and R3 sent 16 and 18.
_RACK_POSITION_BASE = 15
RACK_POSITIONS = tuple(range(1, len(_RACK_NOZZLE_IDS) + 1))

# The rack carriage's own ``nozzle.info`` entry -- the nozzle it is holding right
# now. Physical id 1 is the fixed hotend (``_FIXED_NOZZLE_ID``), so the other
# carriage entry is 0: MQTT extruder 0, the rack side (``_RACK_EXTRUDER_ID``).
_RACK_CARRIAGE_NOZZLE_ID = 0


def rack_position_to_nozzle_id(position: int) -> int | None:
    """Physical nozzle id for a 1-based rack position, or None if out of range."""
    if not isinstance(position, int) or isinstance(position, bool):
        return None
    if position not in RACK_POSITIONS:
        return None
    return _RACK_POSITION_BASE + position


def _rack_slot_is_eligible(slot: dict, diameter: str, volume_type: str) -> bool:
    """Whether a live rack slot can print a group wanting this nozzle.

    Mirrors the filter BambuStudio applies in its own picker: the position has
    to hold a nozzle at all, and that nozzle has to match the slice's diameter
    and flow type. A mismatch here is not cosmetic -- it is the printer being
    asked to lay down a 0.4 extrusion through a 0.2 orifice.
    """
    if not isinstance(slot, dict):
        return False
    slot_diameter = str(slot.get("diameter") or "").strip()
    slot_type = str(slot.get("type") or "").strip()
    if not slot_diameter and not slot_type:
        return False  # empty position

    # "0.40" and "0.4" are the same nozzle spelled two ways -- the 3MF pads,
    # the printer does not.
    try:
        if round(float(slot_diameter), 2) != round(float(diameter), 2):
            return False
    except (TypeError, ValueError):
        return False

    # Flow class: the printer reports a code ("HS00", "HB01"), the slice a volume
    # type ("Standard", "E3D High Flow"). The code's class is read as BambuStudio
    # reads it (``_parse_nozzle_type``); compared only when the slice asks one
    # class and the code gives one, so a printer that omits or garbles the code
    # (``N/A``, ``HS``, an unknown letter, a cutter) is not thereby ruled out.
    wanted = volume_type.strip()
    if wanted not in _ANY_FLOW_VOLUME_TYPES and slot_type:
        slot_flow = _parse_nozzle_type(slot_type)[1]
        if slot_flow and slot_flow != _FLOW_BY_VOLUME_TYPE.get(wanted, f"unknown:{wanted}"):
            return False
    return True


def _rack_by_position(rack_slots: list[dict]) -> dict[int, dict]:
    """Live rack contents keyed by 1-based position, mounted nozzle included.

    The firmware omits a rack id entirely while that nozzle is picked up onto
    the carriage (#943) -- it does not send an empty placeholder. Taking the
    omission at face value would rule the nozzle ineligible for the very print
    that wants it, and it is the single most likely position to be picked,
    because it is the one the last print left mounted.

    The absent id is recoverable only when exactly one is missing: rack ids are
    fixed at 16..21, so a single gap alongside a loaded carriage is that
    carriage's nozzle. Two or more gaps are genuinely ambiguous -- an operator
    with four nozzles in six positions looks the same -- so those stay absent
    and the caller treats them as empty.

    Measured by upstream on an H2C: ``IDs: [16, 1, 21, 19, 18, 0, 20]`` -- both
    carriages present, rack id 17 the lone gap.
    """
    by_position: dict[int, dict] = {}
    carriage: dict | None = None
    for slot in rack_slots or []:
        if not isinstance(slot, dict) or not isinstance(slot.get("id"), int):
            continue
        if slot["id"] == _RACK_CARRIAGE_NOZZLE_ID:
            carriage = slot
            continue
        position = slot["id"] - _RACK_POSITION_BASE
        if position in RACK_POSITIONS:
            by_position[position] = slot

    missing = [position for position in RACK_POSITIONS if position not in by_position]
    if len(missing) == 1 and carriage is not None and (carriage.get("diameter") or carriage.get("type")):
        by_position[missing[0]] = carriage
    return by_position


def resolve_rack_plan_mapping(
    slot_groups: list[int],
    groups: dict[int, dict],
    choice: dict[int, int],
    rack_slots: list[dict],
) -> tuple[list[int] | None, str | None]:
    """Build a physical ``nozzle_mapping`` from a rack plan and a position pick.

    The multi-hotend counterpart to :func:`resolve_rack_nozzle_mapping`. That
    one can only name the single live dock, so a plate wanting a different
    hotend per group is unresolvable to it. Here each group carries its own
    position, which is the operator's choice (upstream #1784) -- the 3MF states
    it nowhere, proven by dispatching one plate twice with different picks and
    diffing the two files down to float noise.

    ``choice`` may be partial or empty; groups it does not name are assigned
    from the live rack, preferring a position already loaded with the group's
    own filament colour and otherwise taking the lowest eligible one.

    Returns ``(wire, None)`` on success, or ``(None, reason)`` where *reason*
    is a sentence naming what could not be satisfied. The caller decides what
    to do with a failure, and the two cases differ: a stale *explicit* pick
    stops the print, while a failed auto-assignment degrades to the #2800 path,
    exactly as before this existed.

    Total by construction, like its sibling: nothing here raises.
    """
    if not isinstance(slot_groups, list) or not slot_groups:
        return None, "the plate lists no filament slots"
    if len(slot_groups) > _RACK_WIRE_SLOTS:
        return None, f"the plate needs {len(slot_groups)} filament slots and the printer takes {_RACK_WIRE_SLOTS}"

    by_position = _rack_by_position(rack_slots)

    # Assign every rack-bound group a position before building the wire, so a
    # group can never be handed one an earlier group already took. Explicit
    # picks are placed first: an auto-assignment must yield to them rather than
    # claim a position the operator asked for.
    assigned: dict[int, int] = {}
    rack_group_ids = sorted(gid for gid, g in groups.items() if g.get("on_rack"))

    for group_id in rack_group_ids:
        position = choice.get(group_id)
        if position is None:
            continue
        group = groups[group_id]
        if rack_position_to_nozzle_id(position) is None:
            return None, f"rack position {position} does not exist"
        if position in assigned.values():
            return None, f"rack position {position} is picked for more than one filament group"
        slot = by_position.get(position)
        if slot is None:
            return None, f"the printer reports nothing at rack position {position}"
        if not _rack_slot_is_eligible(slot, group.get("nozzle_diameter", ""), group.get("volume_type", "")):
            return None, (
                f"rack position {position} holds a "
                f"{slot.get('diameter') or 'missing'} {slot.get('type') or ''} nozzle, "
                f"and the plate needs {group.get('nozzle_diameter')} {group.get('volume_type')}".replace("  ", " ")
            )
        assigned[group_id] = position

    for group_id in rack_group_ids:
        if group_id in assigned:
            continue
        group = groups[group_id]
        eligible = [
            position
            for position in RACK_POSITIONS
            if position not in assigned.values()
            and position in by_position
            and _rack_slot_is_eligible(
                by_position[position], group.get("nozzle_diameter", ""), group.get("volume_type", "")
            )
        ]
        if not eligible:
            return None, (
                f"no free rack position holds a {group.get('nozzle_diameter')} "
                f"{group.get('volume_type')} nozzle for filament group {group_id}"
            )
        # Prefer a position already carrying this group's colour: picking it
        # means the operator does not have to move filament to make the print
        # match what they asked for.
        wanted_colour = str(group.get("filament_color") or "").strip().lstrip("#").upper()[:6]
        assigned[group_id] = next(
            (
                position
                for position in eligible
                if wanted_colour
                and str(by_position[position].get("filament_color") or "").strip().lstrip("#").upper()[:6]
                == wanted_colour
            ),
            eligible[0],
        )

    wire = [-1] * _RACK_WIRE_SLOTS
    for index, group_id in enumerate(slot_groups):
        if not isinstance(group_id, int) or isinstance(group_id, bool) or group_id < 0:
            continue  # slot this plate does not print
        group = groups.get(group_id)
        if group is None:
            return None, f"filament slot {index + 1} names group {group_id}, which the plate does not describe"
        if not group.get("on_rack"):
            wire[index] = _FIXED_NOZZLE_ID
            continue
        nozzle_id = rack_position_to_nozzle_id(assigned[group_id])
        if nozzle_id is None:  # pragma: no cover - assigned only ever holds valid positions
            return None, f"filament group {group_id} resolved to no rack position"
        wire[index] = nozzle_id

    if all(value == -1 for value in wire):
        return None, "the plate assigns no filament to a nozzle"
    return wire, None


def _reports_an_ams_unit(ams_exist_bits: str | int | None) -> bool:
    """Whether a push's AMS unit mask positively names at least one unit."""
    if isinstance(ams_exist_bits, bool):
        return False
    try:
        mask = ams_exist_bits if isinstance(ams_exist_bits, int) else int(ams_exist_bits, 16)
    except (TypeError, ValueError):
        return False
    return mask > 0


def unit_reported_absent(ams_id, ams_list: list, ams_exist_bits, ams_type: object = None) -> bool:
    """Whether a push that does not list AMS unit ``ams_id`` says it is unplugged.

    ``ams_exist_bits`` (hex) carries bit n for AMS unit n — upstream's
    measurement (ad62d1063: an X1C, unit 1 -> "2", unplugged -> "0" with an
    empty list; an H2C, units 0-2 and HT 128 -> "17"), not ours. So an AMS 0-3
    whose bit is clear is gone, and an EMPTY unit list with no bit set means no
    unit at all. Everything else keeps the unit, as the merge always did: a
    partial push lists only some units, the push may carry no bits, and the
    bit of an AMS-HT or an AMS Lite beside other units is not read (all-zero
    bits beside a listed unit are also the shutdown shape, #765).

    A rack AMS (``ams_type`` ZMULTI — only ever on a direct-connected rack) is
    read at its own bit, 13 / 14 (``tray_ids.ams_exist_bit``).
    """
    if ams_exist_bits is None or isinstance(ams_exist_bits, bool):
        return False
    try:
        bits = int(ams_exist_bits, 16) if isinstance(ams_exist_bits, str) else int(ams_exist_bits)
        unit = int(ams_id)
    except (TypeError, ValueError):
        return False
    if bits == 0 and not ams_list:
        return True
    if is_zmulti(ams_type):
        bit = ams_exist_bit(unit, ams_type)
        return bit is not None and not (bits >> bit) & 1
    return 0 <= unit <= 3 and not (bits >> unit) & 1


def apply_tray_exist_bits(
    units: list,
    tray_exist_bits_str: str | int | None,
    *,
    power_on_flag: bool = True,
    ams_exist_bits: str | int | None = None,
    log_label: str | None = None,
    annotate_exists: bool = False,
) -> int:
    """Wipe stale per-tray filament fields on slots whose ``tray_exist_bits`` bit is 0.

    ``tray_exist_bits`` is firmware's canonical "which slots have a spool" bitmask
    (BambuStudio uses it too). For every slot whose bit is 0, promote the tray
    ``state`` to 9 (firmware's "no spool" code) and clear ``tray_type`` /
    ``tray_color`` / ``tray_info_idx`` / ``tag_uid`` / ``tray_uuid`` / ``remain``
    etc so downstream readers (BamDude's AMS card, the VP slicer-facing cache,
    inventory short-circuits keyed on ``state in {9, 10}``) all see one canonical
    empty-slot signal instead of guessing from payload shape (#1322, #147).

    Two callers share this helper to keep their views consistent:

    1. ``_handle_ams_data`` for BamDude's internal AMS state (printer card).
    2. ``virtual_printer.mqtt_bridge._on_printer_raw`` for the cached slicer-
       facing push_status (upstream Bambuddy #1726 — without this the VP would
       forward stale per-tray fields for empty slots, and BambuStudio's Sync
       would render phantom loaded slots).

    Skipped only on the printer-shutdown pattern: all-zero bits paired with
    ``power_on_flag=False`` (#765). Non-zero bits with ``power_on_flag=False``
    is valid idle-printer state (#1365 — X1C between prints) and MUST be applied
    so spool removal is detected without requiring a manual reconnect.

    ⚠️ ``power_on_flag`` is the AMS setting "read spools on power-on", not the
    printer's power: H2-class firmware reports it False always, and any printer
    whose owner turned the setting off does too. So all-zero bits with it False
    are ALSO an AMS with no spool in it — the guard used to freeze every slot
    of such an AMS on its last loaded state, and the card showed "loaded, not
    configured" on four empty slots (2026-11-01, X2D and P1S). What tells the
    two apart is the AMS unit mask the SAME push carries: the shutdown push
    reports no unit (``ams_exist_bits`` 0, the #765 shape), a live empty AMS
    reports its unit (a recorded X2D push: ``ams_exist_bits`` "1",
    ``tray_exist_bits`` "0", ``power_on_flag`` False). Only a positively
    reported unit lifts the guard; a missing or unreadable mask keeps it.

    AMS-HT units (``id`` 128-135) are single-tray dry boxes whose presence bit
    is packed as ONE consecutive bit starting at 16 (``16 + (ams_id - 128)``),
    not at ``ams_id * 4``. This bitmask is the ONLY reliable empty signal for an
    HT: it keeps echoing a stale ``tray_type`` after the spool is pulled, and its
    ``state`` is firmware-variant (loaded reports 11 on H2D, 9 on the firmware in
    upstream #2594). Addressing taken from OrcaSlicer's ``DevFilaSystem.cpp``
    (``is_exists = tray_exist_bits >> (16 + (ams_id - 128))``) and confirmed
    against a live H2D capture where HT-A is bit 16 — loaded ``0x10f7f``, empty
    ``0xf7f`` (upstream #2670). We have no AMS-HT here to re-derive it from.

    ``tray_exist_bits_str`` is expected as a hex string (firmware sends it that
    way). Ints are tolerated for defensive symmetry but typically not seen on
    the wire. ``None`` / empty / unparseable → no-op.

    ``annotate_exists`` writes a per-tray ``exists`` bool (from the bitmask) on
    every processed slot. This is firmware's authoritative "spool physically
    present" signal — the same one BambuStudio uses to draw a ``?`` for a
    non-RFID spool in an otherwise-unidentified slot. BamDude's AMS card keys
    empty-vs-unknown off it so a non-Bambu spool shows ``?`` instead of "Empty"
    (upstream #2527). Only the internal (printer-card) caller sets this; the VP
    bridge leaves it False so the ``exists`` key never reaches the slicer wire
    format.

    Mutates ``units`` in place. Returns the number of slots cleared.
    """
    if tray_exist_bits_str is None or tray_exist_bits_str == "":
        return 0
    try:
        if isinstance(tray_exist_bits_str, int):
            tray_exist_bits = tray_exist_bits_str
        else:
            tray_exist_bits = int(tray_exist_bits_str, 16)
    except (ValueError, TypeError):
        return 0
    if isinstance(tray_exist_bits_str, bool) or tray_exist_bits < 0:
        return 0
    if tray_exist_bits == 0 and not power_on_flag and not _reports_an_ams_unit(ams_exist_bits):
        return 0
    if not isinstance(units, list):
        return 0

    cleared = 0
    for ams_unit in units:
        if not isinstance(ams_unit, dict):
            continue
        ams_id_raw = ams_unit.get("id")
        if ams_id_raw is None:
            continue
        try:
            ams_id = int(ams_id_raw) if isinstance(ams_id_raw, str) else ams_id_raw
        except (ValueError, TypeError):
            continue
        if not isinstance(ams_id, int):
            continue
        # Fold the A2L AMS-Lite's physical id (16) onto its normalised one (6)
        # HERE rather than relying on the caller, because the two callers do not
        # agree: ``_handle_ams_data`` reads state normalised at ingest, while the
        # VP bridge does its own ``json.loads`` on the raw payload and still
        # holds 16. Without this the docstring's promise below — "the A2L-Lite,
        # normalised to id 6, lands at bits 24-27" — is simply untrue for one of
        # them, and that unit falls out of the range guard and gets no cleanup at
        # all: empty slots keep their stale filament and BambuStudio paints
        # phantom loaded spools through the VP (upstream Bambuddy #2699).
        ams_id = normalize_am_unit_id(ams_id)
        # The bit comes from ``tray_ids.tray_flag_bit`` (Studio's
        # ``get_tray_flag_bit``): an AMS-HT (id 128-135) is a single-tray dry box
        # whose presence bit is ONE consecutive bit starting at 16 —
        # ``16 + (ams_id - 128)`` — not ``ams_id * 4``, which would overflow past
        # bit 512; a rack AMS (AMS 3H / 3P) sits at its global id (28 + slot /
        # 37 + slot); a regular AMS (and the A2L-Lite, normalised to id 6, which
        # lands at bits 24-27) at ``ams_id * 4 + tray_id``.
        #
        # Anything else has no layout we know, so it is skipped rather than
        # guessed at.
        pair = unit_type({**ams_unit, "id": ams_id})
        kind = pair[1] if pair is not None else None
        if tray_flag_bit(ams_id, 0, kind) is None:
            continue
        for tray in ams_unit.get("tray", []):
            if not isinstance(tray, dict):
                continue
            tray_id_raw = tray.get("id")
            if tray_id_raw is None:
                continue
            try:
                tray_id = int(tray_id_raw) if isinstance(tray_id_raw, str) else tray_id_raw
            except (ValueError, TypeError):
                continue
            if not isinstance(tray_id, int):
                continue
            global_bit = tray_flag_bit(ams_id, tray_id, kind)
            if global_bit is None:
                continue
            slot_exists = (tray_exist_bits >> global_bit) & 1
            if annotate_exists:
                tray["exists"] = bool(slot_exists)
            if slot_exists:
                continue
            tray["state"] = 9
            if tray.get("tray_type"):
                if log_label:
                    logger.debug(
                        f"[{log_label}] Clearing empty slot: AMS {ams_id} slot {tray_id} "
                        f"(tray_exist_bits bit {global_bit} = 0)"
                    )
                tray["tray_type"] = ""
                tray["tray_sub_brands"] = ""
                tray["tray_color"] = ""
                tray["tray_id_name"] = ""
                tray["tag_uid"] = "0000000000000000"
                tray["tray_uuid"] = "00000000000000000000000000000000"
                tray["tray_info_idx"] = ""
                tray["remain"] = 0
                cleared += 1
    return cleared


def _merge_vt_tray(existing: object, incoming: list, *, preserve_other_slots: bool = False) -> list:
    """Overlay an external-spool report onto what we already know, per slot.

    The AMS trays next door have always been merged field-by-field; ``vt_tray``
    was assigned wholesale, so a partial report silently erased every field it
    did not happen to carry. The printer was never wrong — BambuStudio parses
    into a **persistent** ``DevAmsTray`` and its ``DevJsonValParser::ParseVal``
    only writes the keys a message actually contains, which is why BS shows the
    slot correctly configured while our cache has forgotten what is in it.

    ⚠️ **What this cost.** The forgotten field was usually ``tray_type``, and a
    blank type is what ``main.on_ams_change`` compared against the assignment's
    fingerprint — so the spool link on the external slot was deleted, and
    nothing automatic ever restores an ``ams_id=255`` link (auto-assign lives
    inside the ``ams`` loop). Worse, the erasure fed
    ``_maybe_trigger_external_spool_change``, whose identity hash is built from
    exactly the fields that vanished: the truncated report **caused** the
    reconciliation that then believed it.

    Rules, matching the AMS merge:

    * a key absent from the report keeps its previous value;
    * a key present overwrites — including with an empty value, because an
      explicit empty *is* a report (a slot being cleared must still clear);
    * except ``tag_uid`` / ``tray_uuid``, where an empty never overwrites a
      known one. The AMS path documents why: routine pushes carry blank RFID
      fields that would otherwise wipe what the connect-time pushall
      established, and identity is the one thing a partial report has no
      business revoking.
    """
    if not isinstance(existing, list) or not existing:
        return incoming

    def _slot_key(entry: object) -> str | None:
        if not isinstance(entry, dict):
            return None
        raw = entry.get("id")
        return None if raw is None else str(raw)

    previous = {k: e for e in existing if (k := _slot_key(e)) is not None}

    # ⚠️ The printer omits ``id`` entirely on external-slot deltas — including in
    # the reply to our OWN ``extrusion_cali_sel``, which every slot configuration
    # sends right after ``ams_filament_setting``. Live capture::
    #
    #     {"command":"extrusion_cali_sel", "result":"success",
    #      "vt_tray":[{"tray_color":"50543DFF"}]}
    #
    # The ``ams_filament_setting`` reply just before it carries the COMPLETE
    # entry (id, ``tray_type``, filament id) and merges cleanly; this one lands
    # a heartbeat later and, unfixed, threw all of it away.
    #
    # One key, no id. Keyed matching cannot place that, and taking it wholesale
    # erases the type, the filament id **and the slot id** — after which
    # ``previous`` is empty for ever and every later report replaces the cache
    # wholesale too. That cascade is why the slot stayed wrong until somebody
    # reconfigured it by hand, which forces a full pushall.
    #
    # A single cached slot is unambiguous, so an id-less delta belongs to it.
    # More than one (H2D's two external slots) is not, and we do not guess.
    sole_cached = existing[0] if len(existing) == 1 and isinstance(existing[0], dict) else None
    if sole_cached is None and any(isinstance(e, dict) and _slot_key(e) is None for e in incoming):
        # ⚠️ Unplaceable. Returning ``incoming`` here would drop the slots it
        # does not mention; losing one colour update is much the cheaper error.
        return list(existing)

    merged: list = []
    for entry in incoming:
        key = _slot_key(entry) if isinstance(entry, dict) else None
        before = previous.get(key) if key is not None else None
        if before is None and key is None and sole_cached is not None and len(incoming) == 1:
            before = sole_cached
        if not isinstance(entry, dict) or not isinstance(before, dict):
            merged.append(entry)
            continue
        combined = dict(before)
        for field_name, value in entry.items():
            if field_name in ("tag_uid", "tray_uuid") and not value and combined.get(field_name):
                continue
            combined[field_name] = value
        merged.append(combined)
    if preserve_other_slots and merged and all(_slot_key(entry) is not None for entry in merged):
        # An addressed vir_slot delta may mention just one of the two holders.
        previous.update((str(entry["id"]), entry) for entry in merged)
        return sorted(previous.values(), key=_ams_address_key)
    return merged


# BS ``HMSMessageLevel`` (DeviceCore/DevHMS.h). **Lower is worse**, and 0 means
# "the printer sent a level we do not recognise" — not "harmless".
HMS_LEVEL_UNKNOWN = 0
HMS_LEVEL_FATAL = 1
HMS_LEVEL_SERIOUS = 2
HMS_LEVEL_COMMON = 3
HMS_LEVEL_INFO = 4
_HMS_LEVEL_MAX = 5  # BS HMS_MSG_LEVEL_MAX — the exclusive bound on a valid level

# Faults at or below this rank are worth waking somebody for. Used by the
# notification filter; the frontend applies the same ``<= 2`` for its red pip.
HMS_SEVERITY_NOTIFY_THRESHOLD = HMS_LEVEL_SERIOUS

# Actions that send the printer nothing — the printer's own screen owns them, and
# BS treats them the same way. Exported because the HTTP route must NOT run its
# "did the printer answer?" probe for these: with no publish there is no pushall,
# so the probe times out and reports a failure for something that was never a
# transmission.
#
# ``REMOVE_CLOSE_BTN`` is not even a button. BS's ``DeviceErrorDialog.hpp`` marks
# it *"special case, do not show close button"* — a dialog modifier that hides the
# close affordance, which is why it must never be rendered as one.
HMS_UI_ONLY_ACTIONS: frozenset[str] = frozenset(
    {
        "CHECK_ASSISTANT",
        "JUMP_TO_LIVEVIEW",
        "OK_JUMP_RACK",
        "REMOVE_CLOSE_BTN",
        "LOAD_VIRTUAL_TRAY",
        "CANCLE",
        "DBL_CHECK_CANCEL",
    }
)


# BS ``DevStorage::SdcardState`` (DeviceCore/DevStorage.h).
SDCARD_NONE = 0
SDCARD_NORMAL = 1
SDCARD_ABNORMAL = 2
SDCARD_READONLY = 3


def parse_hex_bitfield(value: object) -> int | None:
    """The ``cfg`` / ``fun`` / ``aux`` / ``stat`` quartet arrive as hex STRINGS
    on new-protocol printers and as plain ints on some builds. ``None`` when the
    field is absent or unparseable — distinct from 0, which is "reported, all
    bits clear"."""
    if value is None:
        return None
    try:
        return value if isinstance(value, int) else int(str(value), 16)
    except (ValueError, TypeError):
        return None


def _hms_severity_from_code(code: int) -> int:
    """BS ``DevHMSItem::parse`` — ``msg_level_int = code >> 16``, clamped.

    BS falls back to ``HMS_UNKNOWN`` (0) for an out-of-range level. We fall back
    to **SERIOUS** instead, deliberately: 0 renders as the quietest colour in
    our own severity map, so an unrecognised level would make an unrankable
    fault the least visible thing on the page. A fault we cannot rank is not a
    fault we can afford to whisper.
    """
    level = (code >> 16) & 0xFFFF
    if 0 < level < _HMS_LEVEL_MAX:
        return level
    return HMS_LEVEL_SERIOUS


_TRAY_REPORT_FIELDS = ("ams_id", "slot_id", "tray_id", "extruder_id")
_COMMAND_REPORT_FIELDS = {
    "ams_change_filament": (*_TRAY_REPORT_FIELDS, "target", "curr_temp", "tar_temp"),
    "ams_control": (),
    "ams_filament_setting": (*_TRAY_REPORT_FIELDS, "reason"),
    "extrusion_cali_sel": (*_TRAY_REPORT_FIELDS, "cali_idx"),
    "extrusion_cali_set": (*_TRAY_REPORT_FIELDS, "cali_idx", "reason"),
    "extrusion_cali_del": (*_TRAY_REPORT_FIELDS, "cali_idx", "reason"),
    "ams_filament_drying": ("ams_id", "temp", "cooling_temp", "duration", "mode", "reason"),
    "ams_get_rfid": (*_TRAY_REPORT_FIELDS, "reason"),
}


def _command_report_fields(command: str, report: dict) -> dict[str, int | str]:
    """Keep command correlation and bounded wire values used to diagnose tray and tool actions."""
    if command in ("push_status", "project_file"):
        return {}

    fields = ("sequence_id",)
    if command in _COMMAND_REPORT_FIELDS:
        fields += (*_COMMAND_REPORT_FIELDS[command], "err_code")

    summary = {}
    for name in fields:
        value = report.get(name)
        if (type(value) is int and -(2**31) <= value < 2**32) or (
            isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,10}", value)
        ):
            summary[name] = value

    result = report.get("result")
    if (
        command in _COMMAND_REPORT_FIELDS
        and isinstance(result, str)
        and result.lower() in ("success", "fail", "failed")
    ):
        summary["result"] = result
    if command == "ams_control" and report.get("param") in ("resume", "reset", "pause", "done", "abort"):
        summary["param"] = report["param"]
    return summary


def _log_command_verdict(serial: str, report: dict, label: str = "response") -> None:
    command = report["command"]
    fields = _command_report_fields(command, report)
    logger.info("[%s] %s %s: %s", serial, command, label, " ".join(f"{key}={value}" for key, value in fields.items()))


def _print_error_severity(error: int) -> int:
    """Rank a ``print_error`` from the top nibble of its low half.

    ⚠️ **This is ours, not BambuStudio's.** BS assigns ``print_error`` no level
    at all — it looks the code up and shows a dialog
    (``DeviceErrorDialog.cpp``), so there is no parity to copy here. The mapping
    below is this repo's own long-standing reading of the code space,
    documented beside the ``< 0x4000`` filter in ``_update_state``:
    ``0x4xxx`` fatal, ``0x8xxx`` warning, ``0xCxxx`` prompt.

    It replaces a hardcoded COMMON, which ranked a fatal print error the same as
    a prompt. Anything outside the three known prefixes keeps that old constant,
    because an unfamiliar shape is exactly where a guessed rank would be wrong.
    """
    nibble = (error >> 12) & 0xF
    if nibble == 0x4:
        return HMS_LEVEL_FATAL
    if nibble == 0x8:
        return HMS_LEVEL_COMMON
    if nibble == 0xC:
        return HMS_LEVEL_INFO
    return HMS_LEVEL_COMMON


@dataclass
class SetupAttempt:
    """A start this client watched from PREPARE/SLICING that has not reached RUNNING yet.

    A print can end in preparation: it pauses (AMS, filament, a calibration fault) and is
    cancelled, or the printer rejects it. It never reports RUNNING, so the RUNNING-based
    completion rules cannot see it, and the latch of the previous print blocks #1111. While
    an attempt is armed it alone decides completion on each frame, from its own frames —
    never from ``PrinterState``, whose counters still describe the previous print.

    ``run_id`` comes only from the attempt's own status frames (an echo before it, an ack or
    an id of an earlier print is never its address); ``last_state`` is its last PREPARE /
    SLICING / PAUSE status. ``hms_array`` / ``hms_scalar`` are the attempt's own reports of
    the two HMS channels, decoded from its frames: the live list still holds the previous
    print's faults on a channel the attempt never reported, and it drops a register value
    that repeats a code already on the card. Vault: ``pause-before-running-spec-r7``.
    """

    run_id: str | None = None
    last_state: str = "PREPARE"
    filename: str | None = None
    subtask_name: str | None = None
    total_layers: int | None = None
    hms_array: list | None = None
    hms_scalar: object | None = None


@dataclass(frozen=True)
class DryingCycleEnd:
    """What was seen of one AMS drying cycle, reported when it ends (upstream 84f320b85).

    ``peak_minutes`` is the highest ``dry_time`` a status frame showed during
    the cycle and ``remaining_minutes`` the last one before it fell to 0.
    ``start_seen`` says the countdown was watched rising from an observed 0;
    when it was not (the cycle was met already counting) the peak is only a
    lower bound on the length. ``target_temp`` / ``target_hours`` are known
    only for a cycle BamDude started — the printer never reports them.
    ``interrupted`` says the cycle did not end on its own (upstream #3714): it
    was cut off while the printer was out of sight (a power loss, #3662), or
    BamDude sent its stop. A countdown that was all but run out when the stop
    went is still a stopped cycle, never a finished one.

    ``slots`` are the slots the cycle dried (upstream #3891). None is the whole
    unit, as on every AMS but a rack AMS: an AMS 3H dries only the two slots of
    its drying zone, an AMS 3P only those of the P3C's dryer. An empty tuple is
    a rack AMS whose dryer never reported its slots: no slot is known dried.
    """

    ams_id: int
    remaining_minutes: int
    peak_minutes: int
    start_seen: bool
    target_temp: int | None = None
    target_hours: int | None = None
    interrupted: bool = False
    slots: tuple[int, ...] | None = None


@dataclass
class HMSError:
    """Health Management System error from printer."""

    code: str
    attr: int  # Attribute value for constructing wiki URL
    module: int
    severity: int  # 1=fatal, 2=serious, 3=common, 4=info
    message: str = ""
    # User-facing remediation actions from the bundled HMS catalog (e.g. "RESUME_PRINTING",
    # "CHECK_ASSISTANT"). Defaults to an empty list rather than None so the field always
    # satisfies HMSErrorResponse.actions: list[str] — a code path that builds an HMSError
    # without explicitly passing actions can't silently land None on the schema boundary.
    actions: list[str] = field(default_factory=list)
    # The `subtask_id` snapshotted from PrinterState when this error surfaced; Bambu's
    # HMS-aware commands echo it back as `job_id`. None for idle errors with no job.
    job_id: str | None = None
    # Canonical hex identifier for the firmware's `err` matching: 16 chars for the
    # 64-bit `hms[]` array path (`f"{attr:08X}{code:08X}"`), 8 chars for the 32-bit
    # `print_error` path. The frontend echoes this back to execute_hms_action; the
    # truncated 8-char short code the firmware silently rejects on H2C and hms[]-sourced
    # faults (#1830).
    full_code: str = ""

    @property
    def short_code(self) -> str:
        """``MMMM_EEEE`` — the lossy form the catalogue and the printer's own
        screen are keyed by (e.g. ``0300_8004``).

        Reconstructed rather than stored because both producing branches already
        derive it the same way: the ``hms[]`` path puts the module in
        ``attr``'s high half, and the ``print_error`` path stores the whole
        32-bit value in ``attr`` — whose high half is, again, the module.

        It is a property because this formula had grown **three** copies (the
        parser, the duplicate check, the WebSocket payload) and was about to
        grow a fourth in the pause classifier. Three copies of a lossy
        conversion is how one of them ends up subtly different.
        """
        try:
            error = int(self.code.replace("0x", ""), 16) if self.code else 0
        except ValueError:
            error = 0
        return f"{(self.attr >> 16) & 0xFFFF:04X}_{error & 0xFFFF:04X}"


# HMS short codes the firmware emits during normal user-cancel sequences.
# These aren't faults — they're status echoes that confirm the cancel happened.
# Filtering them at parse-time keeps them out of state.hms_errors entirely,
# so they don't drive the printer card's "X problem" badge, the red pip, or
# any other consumer that treats hms_errors as the active-fault list.
_HMS_USER_ACTION_CODES: frozenset[str] = frozenset(
    {
        "0300_400C",  # "The task was canceled."
        "0500_400E",  # "Printing was cancelled."
    }
)

# "Device is busy and cannot start new task." The firmware's refusal of a
# start-print it will not accept — see _ACTIVE_PRINT_STATES above, which exists
# because of this very code. It is a rejected request, not a fault of the
# machine, and while a print is RUNNING it is doubly harmless: nothing of ours
# is asking (the scheduler refuses a busy printer first), so it is an echo of
# something the cloud, Handy or a stray reconnect asked for.
#
# ⚠️ NOT added to _HMS_USER_ACTION_CODES, which drops codes unconditionally.
# This one is dropped ONLY mid-print. Idle, the same code means a start-print
# was refused and the operator has every reason to see it.
#
# ⚠️ Left on the printer it is not merely noise: on some models (A1 mini
# reported) an uncleared 0500_4004 cancels the RUNNING job, which is why the
# guard also clears it rather than only hiding it.
_DEVICE_BUSY_CODE = "0500_4004"

# The printer repeats print_error in every push_status until it is cleared, so
# an unacknowledged clean_print_error would be re-sent about once a second.
_DEVICE_BUSY_CLEAR_INTERVAL = 30.0


# "MQTT command verification failed" — the printer's authorization check
# refusing a control command it could not verify (firmware >= 01.08.03.00beta /
# 01.08.05.00). Queries (get_version, extrusion_cali_get, pushall) still answer,
# so the connection looks perfectly healthy while project_file, gcode_line and
# ams_change_filament are all silently dropped — which is exactly how it
# presents: the upload succeeds, the printer echoes our subtask_id, then it sits
# at IDLE forever (upstream Bambuddy #2732).
#
# The 16-char form is load-bearing. This code's meaning lives in ``attr``'s low
# half (0500) and ``code``'s high half (0001); the MMMM_EEEE short code collapses
# it to "0500_0007", which matches nothing in any catalog.
HMS_MQTT_VERIFY_FAILED: str = "0500050000010007"


class KProfileReadError(Exception):
    """The printer's K-profile table could not be READ — not connected, or no reply.

    Not the same thing as an empty table (upstream 080d866fb): a nozzle that
    holds no profiles answers with an empty list. A caller that treats the two
    alike clears a slot's K, re-creates profiles that exist, or files an
    unanswered nozzle as read — so no answer is raised, and each caller decides.
    """


#: A K-profile waiter's "nozzle" for a direct rack's whole-table read — no diameter matches it.
FULL_KPROFILE_TABLE = "*"


@dataclass
class KProfile:
    """Pressure advance (K) calibration profile from printer."""

    slot_id: int
    extruder_id: int
    nozzle_id: str
    nozzle_diameter: str
    filament_id: str
    name: str
    k_value: str
    n_coef: str = "0.000000"
    ams_id: int = 0
    tray_id: int = -1
    setting_id: str | None = None
    #: Which hotend measured it (BS ``PACalibResult::nozzle_pos_id`` / ``nozzle_sn``): a direct
    #: rack's ``0x10 + addr`` (0 / 1 normalised to the mounted hotend's), -1 / "" when not reported.
    #: Provenance only — Studio selects a slot's K by filament, diameter and flow.
    nozzle_pos: int = -1
    nozzle_sn: str = ""


# Mirror BS DevNozzleSystem.cpp:609-647 — canonical names from PrintConfig.hpp:303-319.
# Long-form names the firmware emits on P1/A1/A1mini for older protocol versions.
_NOZZLE_FULL_NAME_MAP: dict[str, str] = {
    "undefine": "undefine",
    "hardened_steel": "hardened_steel",
    "stainless_steel": "stainless_steel",
    "tungsten_carbide": "tungsten_carbide",
    "brass": "brass",
    "E3D": "E3D",
}

# 4-char-code material codes (positions 2-3).
_NOZZLE_MATERIAL_CODE_MAP: dict[str, str] = {
    "00": "stainless_steel",
    "01": "hardened_steel",
    "05": "tungsten_carbide",
}

# 4-char-code flow letters (position 1), copied from BS ``_str2_nozzle_flow_type``.
#
# ⚠️ **``E`` is plain High Flow and ``B`` is the E3D one** — not the other way
# round, which is what the letter shapes suggest. BS maps ``E -> H_FLOW`` and
# ``B -> E_FLOW``, and we were missing ``B`` entirely: an ``HB00`` nozzle fell
# through to the default and was labelled Standard, so touching the field in the
# UI wrote back a flow class the nozzle does not have.
_NOZZLE_FLOW_LETTER_MAP: dict[str, str] = {
    "S": "standard",
    "H": "high_flow",
    "A": "standard",
    "X": "standard",
    "E": "high_flow",
    "U": "tpu_high_flow",
    # TPU285 (``T_FLOW``): an H3C / P3C rack hotend for 2.85 mm TPU (``HT01``).
    "T": "tpu285",
    "B": "e3d_high_flow",
}


def nozzle_counter(value: object) -> int | None:
    """A nozzle's own counter from its ``nozzle_info`` entry, or None when absent.

    BambuStudio reads two (``DevNozzleSystem``, "maybe not contains"): ``p_t``,
    the seconds this nozzle has printed, and ``c_t``, how many times it has been
    switched into use. Firmware that does not report one leaves it out, and that
    stays None so the card shows nothing rather than a confident zero. A bool is
    an int to Python but never a count.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return int(value)


def _parse_nozzle_type(raw: str | None) -> tuple[str, str]:
    """Decode the printer's nozzle_type into (material, flow).

    Mirrors BS DevNozzleSystem.cpp::s_parse_nozzle_type. Three supported
    formats: canonical long names ("stainless_steel"), 4-char codes
    ("HS00"), and "N/A". Returns ("", "") when the value is empty or
    unrecognized so callers can leave NozzleInfo defaults intact.

    The device's ``nozzle_type`` is the short code; a calibration ``nozzle_id``
    is the long form ("HS00-0.4"). Both are read by the same slice positions,
    which is why the length check is ``>= 4`` and not ``== 4``.
    """
    if not raw:
        return "", ""
    s = str(raw).strip()
    if not s:
        return "", ""
    if s in _NOZZLE_FULL_NAME_MAP:
        return _NOZZLE_FULL_NAME_MAP[s], ""
    if s == "N/A":
        return "undefine", ""
    if len(s) >= 4:
        # As BS: only a hotend code (``H…``) carries a flow letter and a
        # material; ``C…`` is a cutter (no nozzle, no class); any other first
        # letter gives nothing.
        if s[0] == "H":
            flow = _NOZZLE_FLOW_LETTER_MAP.get(s[1:2], "")
            material = _NOZZLE_MATERIAL_CODE_MAP.get(s[2:4], "")
            return material, flow
        if s[0] == "C":
            return "undefine", ""
    return "", ""


def _is_nozzle_code(raw: str) -> bool:
    """Whether a reported ``type`` is a code (``N/A`` or four characters or more), not a full material name."""
    s = str(raw).strip()
    return s == "N/A" or (len(s) >= 4 and s not in _NOZZLE_FULL_NAME_MAP)


def _apply_nozzle_type(nozzle: "NozzleInfo", raw: object) -> None:
    """Write a reported nozzle ``type`` into ``nozzle``.

    BambuStudio builds the nozzle afresh from every report, so a code that gives
    no class (``N/A``, a cutter, an unknown letter) leaves the class unread —
    never the last one read. A full material name (``hardened_steel``) carries
    no class and leaves it alone.
    """
    material, flow = _parse_nozzle_type(str(raw))
    if material:
        nozzle.nozzle_type = material
    if flow:
        nozzle.nozzle_flow = flow
    elif _is_nozzle_code(str(raw)):
        nozzle.nozzle_flow = ""


@dataclass
class NozzleInfo:
    """Nozzle hardware configuration.

    Stores the *decoded* values per BS — ``nozzle_type`` is the canonical
    material name ("stainless_steel" / "hardened_steel" / ...), not the
    raw 4-char code. ``nozzle_flow`` is the parsed flow class
    ("standard" / "high_flow" / "tpu_high_flow" / "e3d_high_flow"). Diameter stays as the
    string the firmware reported.
    """

    nozzle_type: str = ""
    nozzle_flow: str = ""
    nozzle_diameter: str = ""


@dataclass
class ModuleInfo:
    """One entry from the get_version module list — the printer body or an
    accessory (AMS unit, filament buffer/hub, exhaust fan, …). Populated in
    ``_handle_version_info``; only modules with a display name (``product_name``)
    are kept. Surfaced read-only in the Printer Settings → Add-ons tab.
    """

    name: str = ""  # module name, e.g. "ota", "n3f/0", "ahb", "eef"
    product_name: str = ""  # e.g. "Bambu Lab X2D", "AMS 2 Pro (1)"
    hw_ver: str = ""
    sw_ver: str = ""
    serial: str = ""


@dataclass(frozen=True)
class ReportedModule:
    """One accessory a module report names (spec equipment-wear §2): its module name, its serial as
    the printer sent it (None when it sent none) and, for an AMS, its unit -- normalised as the
    version cache files it (A2L's Lite 16 is 6)."""

    name: str
    serial: str | None
    ams_unit: int | None


@dataclass(frozen=True)
class ModuleReport:
    """The accessories of a ``get_version`` answer BamDude asked for in this connection -- the only
    proof the stock moves an accessory by. The printer body and its internal boards are not in it."""

    modules: tuple[ReportedModule, ...]


def _module_ams_unit(name: str) -> int | None:
    if not any(name.startswith(prefix) for prefix in _AMS_MODULE_PREFIXES):
        return None
    try:
        return normalize_am_unit_id(int(name.split("/", 1)[1]))
    except (ValueError, IndexError):
        return None


@dataclass
class ExtrusionCaliResult:
    """One row from push ``extrusion_cali_get_result`` (X1 auto-cali path).

    PrinterState.extrusion_cali_results accumulates these between
    ``extrusion_cali_start`` and the matching done-event. UI drains the
    list when the user clicks Save on the auto-cali results page.
    """

    tray_id: int = 0
    ams_id: int = 0
    slot_id: int = 0
    extruder_id: int = 0
    nozzle_diameter: float = 0.4
    nozzle_volume_type: str = "standard"
    filament_id: str = ""
    setting_id: str = ""
    k_value: float = 0.0
    n_coef: float = 0.0
    confidence: int = -1
    #: BS reads the key ``nozzle_pos`` (``DevCalib.cpp:223``); 0 / 1 normalised on a direct rack.
    nozzle_pos_id: int = -1
    nozzle_sn: str = ""


@dataclass
class PACalibHistoryEntry:
    """One row from push ``extrusion_cali_get`` (printer-side 16-slot history).

    Pulled on-demand by the History modal via ``extrusion_cali_query_history``
    so operators can see / pick / delete entries the printer firmware stored.
    """

    cali_idx: int = -1
    name: str = ""
    filament_id: str = ""
    setting_id: str = ""
    nozzle_diameter: float = 0.4
    nozzle_volume_type: str = "standard"
    extruder_id: int = 0
    k_value: float = 0.0
    n_coef: float = 0.0
    nozzle_pos: int = -1
    nozzle_sn: str = ""


@dataclass
class FilaSwitchState:
    """Filament Track Switch (FTS) accessory state.

    The FTS is an external accessory that mediates filament routing between an
    AMS and the printer's extruders. When installed, the AMS no longer has a
    fixed extruder assignment — any slot can be routed to any extruder via the
    track switch. ``aux`` bit 29 is authoritative when firmware sends it;
    ``device.fila_switch`` is only the legacy positive fallback. Upstream
    Bambuddy #1162.
    """

    installed: bool = False
    # in[track] = currently loaded slot for that track (-1 = empty). The slot
    # value is normalised to BamDude's global tray ID (-1 = no verified slot).
    in_slots: list[int] = field(default_factory=list)
    # out[track] = extruder this track terminates at (0 = right/main, 1 = left;
    # -1 = firmware's unknown sentinel or malformed data).
    out_extruders: list[int] = field(default_factory=list)
    stat: int = 0  # status flags (0 = idle)
    info: int = 0  # info flags
    # Internal only: once a generation supplied aux, a later sparse legacy dict
    # must not resurrect an explicitly removed FTS.
    authoritative: bool = False


# ``snow`` uses this for "fed from nothing". BambuStudio special-cases it only on
# single-extruder machines, but 0xFFFF decodes to AMS 255 slot 255, which is no
# slot on any machine, so it is read as empty everywhere.
_EXTRUDER_SLOT_EMPTY = 0xFFFF


@dataclass
class ExtruderSlot:
    """Which AMS slot one hotend is fed from (upstream 9500c046).

    From ``device.extruder.info[i]``: ``snow`` packs the AMS id in bits 8-15 and
    the local slot in bits 0-7, and bit 1 of ``info`` says the hotend holds
    filament (BambuStudio ``DevExtruderSystem::ParseExtruderInfo``). Kept raw —
    unlike ``PrinterState.h2d_extruder_snow``, which normalises the same field to
    a global tray for ``tray_now`` disambiguation and knows AMS 0-3 only.
    ``tray_now`` cannot stand in for it: it is one value for the whole printer.
    """

    ams_id: int | None = None
    slot_id: int | None = None
    has_filament: bool = False
    status_observation: tuple[int, datetime] | None = field(default=None, compare=False)

    def holds(self, ams_id: int, slot_id: int) -> bool:
        return self.ams_id == ams_id and self.slot_id == slot_id


@dataclass
class PrintOptions:
    """AI detection and print options from xcam data."""

    # Core AI detectors
    spaghetti_detector: bool = False
    print_halt: bool = False
    halt_print_sensitivity: str = "medium"  # Spaghetti sensitivity
    first_layer_inspector: bool = False
    printing_monitor: bool = False  # AI print quality monitoring
    buildplate_marker_detector: bool = False
    allow_skip_parts: bool = False
    # Additional AI detectors - decoded from cfg bitmask
    nozzle_clumping_detector: bool = True
    nozzle_clumping_sensitivity: str = "medium"
    pileup_detector: bool = True
    pileup_sensitivity: str = "medium"
    airprint_detector: bool = True
    airprint_sensitivity: str = "medium"
    auto_recovery_step_loss: bool = True  # Uses print.print_option command
    filament_tangle_detect: bool = False
    # New flags added for the Printer Settings dialog. Each is bool|None
    # (None = "printer hasn't reported"); the rest of the dataclass uses
    # plain bool defaults — we keep the original defaults intact and only
    # surface None for the new ones via the API.
    nozzle_blob_detect: bool | None = None
    sound_enable: bool | None = None
    save_remote_to_storage: int | None = None
    air_purification: int | None = None  # 0 Off / 1 Inside / 2 Outside
    # Open-door detection setting (BS DoorOpenCheckState): 0 Disable / 1 Notification
    # (warning) / 2 Pause print. Read from cfg bits 20-21; written via system/set_door_stat.
    open_door_check: int | None = None
    # Idle heating protection (BS): 0 Off / 1 On / 2 Unavailable (read-only — the
    # printer's heating-maintenance function is active). Read from cfg bits 32-33.
    idle_heating_protect: int | None = None
    # Live capability bits for the Safety tab (fun bit 12 / bit 62).
    support_open_door: bool = False
    support_idle_heating: bool = False
    plate_type_detect: bool | None = None  # build_plate_marker_detect echo
    plate_align_check: bool | None = None
    snapshot_enabled: bool | None = None
    fod_check: bool | None = None
    displacement_detection: bool | None = None
    # Phase-3b BS-parity rows (unverified — no local hardware reports these)
    nozzle_blob_v2: int | None = None  # smart nozzle blob: 0 off / 1 on / 2 auto (cfg 43-44)
    air_print_nonvisual: bool | None = None  # sensor air-print (home_flag bit 28)
    ai_monitoring_sensitivity: str | None = None  # legacy AI monitoring (cfg 13-14)


@dataclass
class PrinterState:
    connected: bool = False
    connection_generation: int = 0
    feed_telemetry: FeedTelemetry = field(default_factory=FeedTelemetry)
    fts_pending_confirmation: bool = False
    state: str = "unknown"
    current_print: str | None = None
    subtask_name: str | None = None
    progress: float = 0.0
    remaining_time: int = 0
    layer_num: int = 0
    total_layers: int = 0
    temperatures: dict = field(default_factory=dict)
    raw_data: dict = field(default_factory=dict)
    gcode_file: str | None = None
    subtask_id: str | None = None
    # Scheme+path of the ``project_file`` dispatch that started the print now
    # running: ``ftp://<name>`` is the card, ``brtc://emmc/<name>`` is internal
    # storage. Cleared when the print ends — see ``_handle_project_file_command``.
    current_project_url: str | None = None
    # The same value, kept sticky for reporting only. The connection diagnostic
    # runs *after* the print that prompted it, so the live field would already
    # be empty by the time anyone asks.
    last_project_url: str | None = None
    hms_errors: list = field(default_factory=list)  # List of HMSError
    hms_array_reported: bool = False
    hms_scalar_reported: bool = False
    # ``hms[]`` entries the operator chose to hide on this printer, kept apart
    # from ``hms_errors`` so every reader of that list goes quiet together while
    # the modal can still show and un-hide them — see services/hms_mute.
    hms_muted: list = field(default_factory=list)  # List of HMSError
    kprofiles: list = field(default_factory=list)  # List of KProfile
    # A direct rack: ``kprofiles`` holds the printer's whole table — a whole-table read
    # was answered on this connection — so a row missing from it is gone (the cache prune).
    kprofiles_complete: bool = False
    # BS ``DevStorage::SdcardState`` — four states, not a bool:
    #   0 NO_SDCARD · 1 HAS_SDCARD_NORMAL · 2 HAS_SDCARD_ABNORMAL · 3 HAS_SDCARD_READONLY
    # New-protocol printers report it in ``aux`` bits 12-13; legacy ones send a
    # ``sdcard`` bool (BS maps that to NORMAL / NO_SDCARD).
    sdcard_state: int = 0
    # ⚠️ Whether ``sdcard_state`` above was ever actually reported. Its default
    # is 0, which is also NO_SDCARD — so without this flag "the printer says
    # there is no card" is indistinguishable from "the printer has not said".
    # Anything that acts on an empty slot must check this first, or a printer
    # that simply has not published yet reads as a fault.
    sdcard_state_seen: bool = False
    # "A card we can actually write a print to", i.e. NORMAL only. ⚠️ This used
    # to be a substring test — ``"HAS_SDCARD" in value`` — so ABNORMAL and
    # READONLY both read as a healthy card, and the firmware-upload gate happily
    # sent a .bin to a card that could not take it.
    sdcard: bool = False
    store_to_sdcard: bool = False  # Store sent files on SD card (home_flag bit 11)
    timelapse: bool = False  # Timelapse recording active
    ipcam: bool = False  # Live view / camera streaming enabled
    # ``print.ipcam.ipcam_dev``, the printer's own word on its built-in camera: True for "1", False for "0", None
    # unknown — any other value, never reported on this connection (services/camera_capability, PR #95).
    ipcam_dev: bool | None = None
    wifi_signal: int | None = None  # WiFi signal strength in dBm
    wired_network: bool = False  # Ethernet connection detected (home_flag bit 18)
    door_open: bool = False  # Enclosure door open (home_flag bit 23 on X1 family, stat bit 23 on X2D)
    # Last classified pause reason — populated by main.on_printer_status_change
    # on the RUNNING→PAUSE edge using ``hms_errors.classify_pause_reason``,
    # cleared back to ``None`` on the PAUSE→RUNNING edge. Surfaces in the
    # status snapshot so frontend can render the cause inline without
    # re-running the HMS table lookup. ``str | None`` not enum since the set
    # of keys is owned by ``hms_errors.PAUSE_REASON_LABELS``.
    pause_reason: str | None = None
    pause_reason_label: str | None = None  # Human-readable text matching the key
    # Wall-clock (epoch seconds, ``time.time()``) at which the current pause
    # started. Populated by ``main._handle_pause_edge`` on the RUNNING→PAUSE
    # transition, cleared back to ``None`` on PAUSE→RUNNING. Surfaces in the
    # status snapshot so the frontend live-counter ("Paused 14 min") survives
    # an F5 / page navigation — without it, the counter would reset to zero
    # on every snapshot poll because there's no other authoritative source
    # for "when did this pause start".
    pause_started_at: float | None = None
    # Nozzle hardware info (for dual nozzle printers, index 0 = left, 1 = right)
    nozzles: list = field(default_factory=lambda: [NozzleInfo(), NozzleInfo()])
    # Module inventory (printer body + accessories) from get_version — Add-ons tab
    modules: list = field(default_factory=list)
    # Per-option print-option support, mirrored from BS DevPrintOptionsParser
    # (home_flag / xcam / cfg / fun / fun2 / named support bools). Populated as
    # messages arrive; compute_printer_supports gates each row on it.
    print_option_support: dict = field(default_factory=dict)
    # P1P enclosure upgrade: unknown until the corresponding MQTT bit arrives.
    upgrade_kit_supported: bool | None = None
    upgrade_kit_installed: bool | None = None
    # What the machine says its heaters will accept. Each is optional because
    # "did not report" is a real answer with its own fallback — see
    # ``utils.temperature_limits``, which owns the precedence.
    nozzle_temp_range: list | None = None
    bed_temp_range: list | None = None
    bed_temperature_limit: int | None = None
    # ⚠️ Mains voltage, ``home_flag`` bit 3. It LOWERS the bed ceiling on the X1
    # and O series (110 instead of 120), which reads backwards until you take it
    # as a fact about the heating element rather than about available power.
    is_220v: bool = False
    # Which axes the printer says are homed — ``home_flag`` bits 0/1/2 (BS
    # ``DevAxis::IsAxisAtHomeX/Y/Z``). Keyed "x"/"y"/"z".
    #
    # ⚠️ **A ``home_flag`` of exactly 0 means all three ARE home**, not none.
    # BS spells it ``m_home_flag == 0 ? true : (m_home_flag & 1) == 1`` — zero is
    # the "nothing reported" sentinel, and reading it as "not homed" would lock
    # every printer that omits the field out of jogging entirely.
    axis_at_home: dict = field(default_factory=lambda: {"x": True, "y": True, "z": True})
    # BS ``check_enable_np``: the print payload carries all four of ``cfg``,
    # ``fun``, ``aux`` and ``stat``. It is how BS decides a machine speaks the
    # new protocol, and it gates the per-extruder ``set_extrusion_length``.
    enable_np: bool = False
    # The two live halves of BS ``MachineObject::is_nozzle_flow_type_supported``
    # (``DeviceManager.hpp:336`` — ``is_enable_np | has_extra_flow_type``), which
    # decides whether a K-profile's Standard / High Flow choice means anything on
    # this machine. See ``printer_configs.supports_nozzle_flow_type``.
    #
    # STICKY: once observed they stay true. BS re-evaluates ``is_enable_np`` on
    # each full parse, but our pushes are frequently partial — a status frame
    # carrying only ``gcode_state`` would otherwise retract a capability the
    # printer has, and the field would flicker in the UI as frames arrive.
    # A capability is a property of the printer, not of one message.
    #
    # ``is_enable_np`` — the push carries the new-protocol quartet
    # (``check_enable_np``, ``DeviceManager.cpp:4280``).
    enable_np: bool = False
    # ``has_extra_flow_type`` — a nozzle frame that also carried ``flag3``
    # (``DeviceManager.cpp:3314-3321``).
    has_extra_flow_type: bool = False
    # BS ``is_enable_ams_np`` — ``flag3`` bit 9 (``DeviceManager.cpp``). With
    # ``enable_np`` it chooses the RFID re-read command; sticky like the two above.
    enable_ams_np: bool = False
    # AI detection and print options
    print_options: PrintOptions = field(default_factory=PrintOptions)
    # Calibration stage tracking (from stg_cur and stg fields)
    stg_cur: int = -1  # Current stage index (-1 = not calibrating)
    stg: list = field(default_factory=list)  # List of stages to execute
    # Air conditioning mode (0=cooling, 1=heating)
    airduct_mode: int = 0
    # ``device.airduct.subMode`` — BS ``m_sub_mode``. On the X2D the SAME part id
    # is a different fan depending on it (part 10 in cooling: 0 → Right(Aux),
    # 1 → Right(Filter)), so a label derived without it is a guess.
    airduct_sub_mode: int = -1
    # Print speed level (1=silent, 2=standard, 3=sport, 4=ludicrous)
    speed_level: int = 2
    # Chamber light on/off
    chamber_light: bool = False
    # True once a lights_report has carried a chamber_light node — the
    # printer has a light we can switch. Off until the first report of a
    # connection; the camera-light lease is a no-op while it is off.
    has_chamber_light: bool = False
    # Active extruder for dual nozzle (0=right, 1=left) - from device.extruder.info[X].hnow
    active_extruder: int = 0
    # Currently loaded tray (global ID): 254/255 = external spools, 255 = no filament on legacy printers
    tray_now: int = 255
    # Firmware's target/previous tray as reported in print.ams (RAW, not globalised):
    #   tray_tar = the slot the paused/loading print now expects
    #   tray_pre = the slot that was loaded before (e.g. the one that ran out)
    # For a single regular AMS these equal the global tray ID; for multi-AMS they
    # are local slot IDs (0-3) that must be resolved against the mapping field, and
    # for AMS-HT they are already global (128-135). 255 = none/idle, 254 = external.
    # Surfaced during a runout PAUSE so the UI can name the expected slot
    # (upstream #2587) — see printer_manager.resolve_expected_tray.
    tray_tar: int = 255
    tray_pre: int = 255
    # The AMS's tray_exist_bits / tray_read_done_bits / tray_reading_bits as ints (the bit of a slot is
    # tray_flag_bit), None until a status frame reports them, then kept from the last one that did. A spool
    # loaded during a print is present but not read until something asks (upstream #3131, G02 C25).
    tray_exist_bits: int | None = None
    tray_read_done_bits: int | None = None
    tray_reading_bits: int | None = None
    # Last valid tray_now (0-253) - survives unload (255) for usage tracking after print completes
    last_loaded_tray: int = -1
    # Pending load target - used to track what tray we're loading for H2D disambiguation
    pending_tray_target: int | None = None
    # AMS status for filament change tracking (from print.ams.ams_status field)
    # ams_status is a combined value: lower 8 bits = sub status, bits 8-15 = main status
    # Main status: 0=idle, 1=filament_change, 2=rfid_identifying, 3=assist, 4=calibration, etc.
    ams_status: int = 0
    ams_status_main: int = 0  # (ams_status >> 8) & 0xFF
    ams_status_sub: int = 0  # ams_status & 0xFF
    # mc_print_sub_stage - filament change step indicator from print.mc_print_sub_stage
    # Used by OrcaSlicer/BambuStudio to track progress during filament load/unload
    mc_print_sub_stage: int = 0
    # AMS mapping for dual nozzle: which slot is active (from ams.ams_exist_bits/tray_exist_bits)
    ams_mapping: list = field(default_factory=list)
    # Per-AMS extruder map: {ams_id: extruder_id} where 0=right/main, 1=left/deputy
    ams_extruder_map: dict = field(default_factory=dict)
    # Firmware-reported fallback groups, keyed by extruder id. ``None`` means
    # this firmware has not reported ``filam_bak``; ``{0: []}`` is an explicit
    # report that the primary extruder has no fallback group.
    ams_backup_groups: dict[int, list[list[int]]] | None = None
    # ---------- AMS system-level user settings (BS "AMS Settings" dialog) ----------
    # Each flag mirrors the corresponding push field from print.ams (insert_flag,
    # power_on_flag, calibrate_remain_flag) and the cfg bitfield (auto_switch
    # bit 10 X1 / bit 18 P1+A1, air-print echo). None means "printer hasn't
    # reported it yet" — distinct from False ("printer says off").
    ams_insertion_update: bool | None = None
    ams_power_on_update: bool | None = None
    ams_remain_capacity: bool | None = None
    ams_auto_switch_filament: bool | None = None
    ams_air_print_detect: bool | None = None
    # ---------- AMS firmware switch (BS DevAmsSystemFirmwareSwitch) ----------
    # The A1's AMS carries two firmware "personalities" and can reflash between
    # them. Everything here comes from ``print.upgrade_state.mc_for_ams_firmware``
    # — BS never hardcodes the names, and neither do we: the device reports its
    # own list, and an id whose meaning we invented is how you reflash an AMS
    # into the wrong personality.
    #
    # ``ams_firmwares`` is BS's ``m_firmwares`` map flattened to a list, ordered
    # by id: [{"id": int, "name": str, "version": str}, …]. Empty means the
    # printer has not offered a switch, which is BS's whole support test
    # (``SupportSwitchFirmware() = !m_firmwares.empty()``).
    ams_firmwares: list = field(default_factory=list)
    # ``current_run_firmware_id`` — what the AMS is running now. BS's IDX_DC
    # (-1) means "not reported"; we use None for the same thing.
    ams_firmware_idx_run: int | None = None
    # ``current_firmware_id`` — what is selected, i.e. what runs after a switch
    # completes. Differs from _run only mid-switch.
    ams_firmware_idx_sel: int | None = None
    # Raw ``status`` string. BS treats exactly "SWITCHING" as in-progress
    # (``IsSwitching()``) and hides the picker while it holds.
    ams_firmware_status: str | None = None
    # ``print.upgrade_state.status`` — the PRINTER's own firmware flash, not the
    # AMS one above. BS's ``is_in_upgrading()`` is this string being one of five
    # values (DevUpgrade.cpp): DOWNLOADING, FLASHING, UPGRADE_REQUEST,
    # PRE_FLASH_START, PRE_FLASH_SUCCESS. Used to refuse an AMS reflash while
    # the printer is already flashing something.
    firmware_upgrade_status: str | None = None
    # ⚠️ Two print-blocking firmware states, both from ``print.upgrade_state``
    # and both arriving over plain LAN MQTT. ``consistency_request`` is a module
    # version mismatch — the printer refuses to print until it is repaired, and
    # an SD-card update is a way to end up there. Neither was read at all, so a
    # printer in either state looked ordinary and simply took no work.
    firmware_consistency_request: bool = False
    firmware_force_upgrade: bool = False
    # ``device.extruder.info[].info`` bit 1 — filament present in that extruder
    # (BS ``DevExtruderSystem.cpp``: ``m_ext_has_filament = get_flag_bits(info, 1)``).
    # Keyed by extruder id. BS refuses an AMS firmware switch while any is loaded.
    ext_has_filament: dict = field(default_factory=dict)
    # Same word, bit 3 — a hotend is physically fitted (BS ``m_has_nozzle``).
    # ⚠️ An absent entry means "this machine cannot tell", not "no hotend": BS
    # initialises the field to true precisely because the A and P series have no
    # such detection. Only an entry that exists and says False may refuse a
    # heat request.
    ext_has_nozzle: dict = field(default_factory=dict)
    # BS ``m_has_timelapse_kit`` (``aux`` bit 26) — the add-on that gives a
    # machine somewhere to write a timelapse without an SD card.
    has_timelapse_kit: bool = False
    # ``device.cam.tl_*_kb`` — free and total space on each timelapse target.
    # Absent keys mean the camera never reported, which is NOT the same as zero
    # free: BS only warns on a value it actually has (``free_kb >= 0``).
    timelapse_storage: dict = field(default_factory=dict)
    # Absolute path of the last finished recording, as the printer reports it
    # (``device.cam.timelapse_path``). Empty while a print is running.
    timelapse_path: str = ""
    # Hold-timer: when we publish an AMS setting command we stamp the flag
    # name here; the push parser skips overwriting the corresponding field
    # while ``time.time() - hold < 3.0``. Avoids the toggle visually flipping
    # back during the half-second printer-confirms-the-change round-trip.
    ams_settings_hold: dict = field(default_factory=dict)  # flag_name -> epoch_seconds
    # Hold-timer for Printer Settings dialog. Same 3 s TTL pattern as
    # ams_settings_hold — keys are flag names ("auto_recovery",
    # "sound_enable", "purify_air", "open_door", "spaghetti_detector", …)
    # mapped to epoch_seconds. Push parser ignores echoes for a key while
    # the hold is active.
    printer_settings_hold: dict = field(default_factory=dict)
    # ---------- Filament Calibration (m062 / Plan 1) ----------
    # Push parser of `print.command=extrusion_cali_get_result` accumulates one
    # ExtrusionCaliResult per filament here. Drained by CalibrationService
    # when the operator clicks Save on the auto-cali results page.
    extrusion_cali_results: list = field(default_factory=list)
    # MQTT sequence_id from the active extrusion_cali_start publish. Helps
    # the parser correlate `print.gcode_file=auto_cali_for_user*` events
    # with our session.
    extrusion_cali_session_id: str | None = None
    # idle | running | completed | failed — drives wizard step transitions
    extrusion_cali_status: str = "idle"
    # Which automatic calibration runs: "pa" (``extrusion_cali``) or "flow"
    # (``flowrate_cali``), and its nozzle — what its result is asked for with.
    extrusion_cali_kind: str | None = None
    extrusion_cali_nozzle: str | None = None
    # 16-slot PA history pulled from `print.command=extrusion_cali_get`.
    # Refreshed on demand from the History modal; consumed read-only.
    extrusion_cali_history: list = field(default_factory=list)
    # Capability flags from printer push.func bitfield + cfg overrides
    is_support_pa_calibration: bool = False
    is_support_auto_flow_calibration: bool = False
    # ``fun`` bit 40 — BS ``DevCalib::ParseSupportNewAutoCalib``. When set, Bambu
    # Studio's automatic Flow Dynamics (PA) calibration takes ``CALI_METHOD_NEW_AUTO``
    # (a sliced print the printer measures) and never the classic ``extrusion_cali``
    # mode 0 (``PressureAdvanceWizard::on_cali_action``).
    is_support_new_auto_cali: bool = False
    # Whether the device accepts USER filament presets on AMS slots (BS reads
    # home_flag bit 22 / a literal ``support_user_preset`` push field / fun
    # bit 11). Gates sending custom P* family ids in slot assignment.
    support_user_preset: bool = False
    # Live device-calibration support flags (Device page → Calibration dialog),
    # keyed by the MQTT field name (support_lidar_calibration,
    # support_nozzle_offset_calibration, support_high_tempbed_calibration,
    # support_clump_position_calibration, support_motor_noise_cali,
    # support_ai_monitoring, support_bed_leveling). Only the keys the printer
    # actually reported are present; the API resolver merges these OVER the
    # per-model base matrix (hybrid gating, mirrors BambuStudio).
    device_cali_support: dict = field(default_factory=dict)
    # Filament Track Switch (FTS) accessory — when installed, AMS info reports
    # bits 8-11 = 0xE (uninitialized) because routing is dynamic. Upstream #1162.
    fila_switch: "FilaSwitchState" = field(default_factory=lambda: FilaSwitchState())
    # Per-AMS switch-inlet binding as READ from the AMS ``info`` bits 24-27 of
    # every unit reporting extruder 0xE: {ams_id: "A" | "B"}. Recorded whether or
    # not a switch is known yet, because the AMS block is parsed before the
    # switch block on a frame carrying both; ``utils/fila_switch.inlet_bindings``
    # exposes it only while a switch is installed (without one, 0xE is an
    # uninitialised unit and those bits mean nothing). Upstream 7a42e0a7.
    ams_switch_inlet_seen: dict = field(default_factory=dict)
    # BS ``ams_preload_version`` (``fun2`` bits 21-22); None until a push carries
    # ``fun2``. With preload (>= 1) the firmware parks the outgoing filament at
    # the track switch and pre-feeds the next one from the OTHER inlet — what
    # makes a split across the two inlets faster (print dialog's inlet
    # recommendation, ``utils/ftsArrangement.ts``).
    ams_preload_version: int | None = None
    # BS ``is_support_filament_manual_multi_color`` (``fun2`` bit 23): the printer
    # takes a configured slot's colour from ``cols`` / ``ctype`` in
    # ``ams_filament_setting`` (the H3C among them, upstream #3767). Only full
    # reports carry ``fun2``, so it keeps its value between them.
    manual_multi_color: bool = False
    # Plate dispatched by BamDude for the current print (#1166). Some firmware
    # versions (P1S 01.10.00.00) only put the .3mf filename in
    # ``print.gcode_file``, so the regex used to derive the plate number from
    # the path always falls back to plate 1 — and the printer card shows the
    # wrong thumbnail. When BamDude dispatches the print itself we know the
    # plate authoritatively; we record it here and prefer it over the
    # ``gcode_file`` regex. The subtask field guards against staleness: if the
    # printer is currently running a different subtask (e.g. a Studio-direct
    # dispatch on the same machine), these values are ignored. Cleared on
    # disconnect.
    dispatched_plate_id: int | None = None
    dispatched_subtask: str | None = None
    # H2D per-extruder tray_now from snow field: {extruder_id: normalized_global_tray_id}
    # snow encodes AMS ID in high byte: ams_id = snow >> 8, slot = snow & 0xFF
    h2d_extruder_snow: dict = field(default_factory=dict)
    # Which AMS slot each hotend is fed from, raw: {extruder_id: ExtruderSlot}.
    # Only printers that report ``device.extruder.info`` fill it; a frame without
    # the block keeps the last answer. See ExtruderSlot.
    extruder_slots: dict = field(default_factory=dict)
    # H2C nozzle rack: full device.nozzle.info array for tool-changer printers (>2 nozzles)
    nozzle_rack: list = field(default_factory=list)
    # Which rack position the swap is headed for (`tar_id`) and where it came
    # from (`src_id`). Mid-swap they differ, so dispatch prefers tar_id and
    # falls back to src_id. Both are STICKY — the field is only pushed when it
    # changes, so an absent key must leave the last known value alone rather
    # than reset it to None.
    nozzle_rack_src_id: int | None = None
    nozzle_rack_tar_id: int | None = None
    # The rack type ``print.device.holder`` names (``tray_ids.direct_rack_type_from_holder``):
    # above 0 a direct-connected rack (H3C, P3C), 0 the H2C's RackType_AB, None never
    # seen — then the model's config decides. Sticky: the holder is pushed on change.
    direct_rack_type: int | None = None
    # A direct rack's holder and hotends as Studio reads them (``utils/direct_rack``):
    # ``holder.stat`` (above 0: the rack is moving), ``holder.info2`` raw (bit 0 the
    # rack setup, bits 5 + addr each dock's docking calibration), and the
    # ``device.nozzle`` masks ``exist`` (by full nozzle id) and ``hc`` (by addr).
    # Sticky like the holder: absent from a frame, the last value stands.
    rack_holder_status: int | None = None
    rack_holder_info2: int | None = None
    nozzle_exist_mask: int | None = None
    nozzle_hc_mask: int | None = None
    # A direct rack: PrintTool 1's external input (255) is the tray now. ``tray_now``
    # 255 is also "nothing loaded"; only the toolhead's ``snow`` tells them apart
    # (0xFF00 the input, low byte 0xFF nothing), so only that parse writes this.
    direct_rack_input_loaded: bool = False
    # A direct rack's filament change as Studio reads it (``BuilderFilamentChangeStatus``,
    # ``utils/direct_rack.FilamentChange``): ``device.extruder.state`` bit 19 (a change is
    # running, with the new protocol), the toolhead's ``info[].stat`` bits 0-7 (its step:
    # 0x04 pull by hand, 0x05 push by hand ...), ``ams.csl`` / ``ams.cs`` (the trays it
    # changes, ``(ams_id << 8) | slot`` → global ids) and ``ams.stat`` bits 0-3 (1:
    # abnormal — Studio offers Retry). Each is read only when its frame carries it.
    filament_change_busy: bool = False
    filament_change_step: int | None = None
    filament_change_slots: list = field(default_factory=list)
    ams_task_abnormal: bool = False
    # ``device.nozzle.state`` bits 13-20 (``GetReadingNozzleIdFlag``): the nozzle id the rack is
    # reading, 0xFF every one; and ``holder.job`` (1 / 3 taking a hotend, 2 placing one).
    rack_reading_flag: int | None = None
    rack_holder_job: int | None = None
    # P3C: the optional "ht" drying module's ``print.device.ht`` (BS62 ``DevHtDryerModule``),
    # merged field by field; None while none was reported. It dries AMS 3P slots 1 and 3.
    ht_dryer: dict | None = None
    # Timestamp of last AMS data update (for RFID refresh detection)
    last_ams_update: float = 0.0
    # Printable objects for skip object functionality: {identify_id: object_name}
    printable_objects: dict = field(default_factory=dict)
    # Objects that have been skipped during the current print
    skipped_objects: list = field(default_factory=list)
    # The most recent command the printer refused, from the one inbound router
    # (``_handle_command_error_reply``). Last verdict, not a list: a command error
    # is one-shot and nothing ever un-reports it, so accumulating them would build
    # a fault log that only grows. ``None`` until a command actually fails.
    last_command_error: dict | None = None
    # Whether the active print's source 3MF supports per-object skipping.
    # Computed from archive.extra_data: requires both ``gcode_label_objects``
    # AND ``exclude_object`` to be True. Used to gate the skip-objects
    # button in the UI — even with N>=2 objects in the metadata, the firmware
    # can only skip them when the gcode carries label_object markers AND
    # the slicer profile enables exclude_object.
    skip_objects_supported: bool = False
    # Fan speeds (0-100 percentage, None if not available for this model)
    cooling_fan_speed: int | None = None  # Part cooling fan
    big_fan1_speed: int | None = None  # Auxiliary fan
    big_fan2_speed: int | None = None  # Chamber/exhaust fan
    heatbreak_fan_speed: int | None = None  # Hotend heatbreak fan
    # ``device.airduct.parts``, keyed by BS part id (AIR_FUN). The ONLY source
    # for fans that are never mirrored into a flat ``big_fanX_speed`` field —
    # notably the second auxiliary fan, which is an add-on kit on the P2S and
    # factory-fitted on the X2D. The list contains only fans that physically
    # exist, so presence here IS the hardware check; there is no model table.
    # Value: {"state", "range_start", "range_end", "func", "type"}.
    airduct_parts: dict[int, dict] = field(default_factory=dict)
    # ``device.airduct.modeList``, keyed by mode id: {"ctrl": [...], "off": [...]}
    # of part ids. A fan listed in ``off`` for the current mode is forced off by
    # the mode and cannot be driven — the printer accepts the command and
    # ignores it, which looks like a broken control.
    airduct_modes: dict[int, dict] = field(default_factory=dict)
    # Tray change history during current print: [(global_tray_id, layer_num), ...]
    # Used by usage tracker to split filament weight on mid-print tray switch
    tray_change_log: list = field(default_factory=list)
    # Firmware version info (from info.module[name="ota"].sw_ver)
    firmware_version: str | None = None
    # Developer LAN mode: parsed from MQTT "fun" field bit 0x20000000
    # True = dev mode ON (no encryption), False = dev mode OFF (encryption required), None = unknown
    developer_mode: bool | None = None
    # Currently executing macro name (set by macro execute endpoint, cleared on stg_cur 11→0)
    macro_executing: str | None = None


# Stage name mapping from BambuStudio DeviceManager.cpp
STAGE_NAMES = {
    0: "Printing",
    1: "Auto bed leveling",
    2: "Heatbed preheating",
    3: "Vibration compensation",
    4: "Changing filament",
    5: "M400 pause",
    6: "Paused (filament ran out)",
    7: "Heating nozzle",
    8: "Calibrating dynamic flow",
    9: "Scanning bed surface",
    10: "Inspecting first layer",
    11: "Identifying build plate type",
    12: "Calibrating Micro Lidar",
    13: "Homing toolhead",
    14: "Cleaning nozzle tip",
    15: "Checking extruder temperature",
    16: "Paused by the user",
    17: "Pause (front cover fall off)",
    18: "Calibrating the micro lidar",
    19: "Calibrating flow ratio",
    20: "Pause (nozzle temperature malfunction)",
    21: "Pause (heatbed temperature malfunction)",
    22: "Filament unloading",
    23: "Pause (step loss)",
    24: "Filament loading",
    25: "Motor noise cancellation",
    26: "Pause (AMS offline)",
    27: "Pause (low speed of the heatbreak fan)",
    28: "Pause (chamber temperature control problem)",
    29: "Cooling chamber",
    30: "Pause (Gcode inserted by user)",
    31: "Motor noise showoff",
    32: "Pause (nozzle clumping)",
    33: "Pause (cutter error)",
    34: "Pause (first layer error)",
    35: "Pause (nozzle clog)",
    36: "Measuring motion precision",
    37: "Enhancing motion precision",
    38: "Measure motion accuracy",
    39: "Nozzle offset calibration",
    40: "High temperature auto bed leveling",
    41: "Auto Check: Quick Release Lever",
    42: "Auto Check: Door and Upper Cover",
    43: "Laser Calibration",
    44: "Auto Check: Platform",
    45: "Confirming BirdsEye Camera location",
    46: "Calibrating BirdsEye Camera",
    47: "Auto bed leveling - phase 1",
    48: "Auto bed leveling - phase 2",
    49: "Heating chamber",
    50: "Adjusting heatbed temperature",
    51: "Printing calibration lines",
    52: "Auto Check: Material",
    53: "Live View Camera Calibration",
    54: "Waiting for heatbed temperature",
    55: "Auto Check: Material Position",
    56: "Cutting Module Offset Calibration",
    57: "Measuring Surface",
    58: "Thermal Preconditioning",
    59: "Homing Blade Holder",
    60: "Calibrating Camera Offset",
    61: "Calibrating Blade Holder Position",
    62: "Hotend Pick and Place Test",
    63: "Waiting for Chamber temperature",
    64: "Preparing Hotend",
    65: "Calibrating nozzle clumping detection",
    66: "Purifying the chamber air",
    # 67-76 as BambuStudio names them (v02.08.02.61). 74 was "Preparing" here,
    # a guess from an H2D; it is the heatbed foreign-object check.
    67: "Measuring Rotary Attachment",
    68: "The toolhead moves above the purge chute",
    69: "Cooling down the nozzle",
    70: "The toolhead moves to the center of the heatbed",
    71: "Active Arc Fitting",
    72: "Hotend Type Detection",
    73: "Build plate alignment detection",
    74: "Heatbed surface foreign object detection",
    75: "Heatbed underside foreign object detection",
    76: "Pre-extrusion before printing",
    77: "Preparing AMS",
}


def get_stage_name(stage: int) -> str:
    """Get human-readable stage name from stage number."""
    try:
        return STAGE_NAMES.get(stage, f"Unknown stage ({stage})")
    except TypeError:
        # ⚠️ ``stage`` is an int by convention only — it comes straight out of
        # the printer's JSON. An unhashable value there would raise from inside
        # the argument list of the stage-change log call, which is evaluated on
        # every transition whatever the log level is set to. Labelling a value
        # must not be able to abort the whole state update.
        return f"Unknown stage ({stage})"


# What the active airduct mode does with one fan. BS's own three outcomes
# (``FanControlNew::update_mode``) — and the middle one is the reason a boolean
# was never enough.
FAN_OFF = "off"  # the mode forces it off; BS writes "Off" where the slider was
FAN_AUTO = "auto"  # firmware drives it; BS writes "Auto" — a reading, not a control
FAN_CTRL = "ctrl"  # the user may set a speed


# BS ``enum AIR_FUN`` — the three fans the old protocol knows about.
FAN_PART_ID_COOLING = 1  # FAN_COOLING_0_AIRDOOR
FAN_PART_ID_AUX = 2  # FAN_REMOTE_COOLING_0_IDX
FAN_PART_ID_CHAMBER = 3  # FAN_CHAMBER_0_IDX

# Jog feedrates, taken from the values BS passes to ``Ctrl_Axis`` at each of its
# arrow buttons (``StatusPanel``). They are not interchangeable — the toolhead
# moves more than three times faster than the bed, and the extruder shares the
# bed's rate rather than the toolhead's.
AXIS_SPEED_XY = 3000
AXIS_SPEED_Z = 900
AXIS_SPEED_E = 900

# ⚠️ Below this, BS refuses to move the extruder at all
# (``TEMP_THRESHOLD_ALLOW_E_CTRL``) and shows a hint instead. Cold extrusion
# grinds a flat onto the filament and packs the gear teeth with the shavings.
EXTRUDER_MIN_TEMP_C = 170.0


def _synthesised_part(speed: int | None) -> dict:
    return {"type": 0, "state": int(speed or 0), "range_start": 0, "range_end": 100}


def _fan_fitted(state, model: str | None, live_key: str, cfg_key: str) -> bool:
    """Whether the machine physically has this fan.

    The printer's own ``support_*`` bool first (BS ``DevFan::ParseV2_0``), the
    mirrored config second, and **False** when neither says — BS's own default
    for ``is_support_aux_fan``. Absent means absent here, unlike most flags in
    this file: inventing a fan gives it a control that silently does nothing.
    """
    live = (getattr(state, "print_option_support", None) or {}).get(live_key)
    if isinstance(live, bool):
        return live
    fw = getattr(state, "firmware_version", None)
    if model and isinstance(fw, str) and fw:
        from backend.app.utils.printer_configs import get_device_support_flags

        cfg = get_device_support_flags(model, fw).get(cfg_key)
        if isinstance(cfg, bool):
            return cfg
    if model:
        from backend.app.utils.printer_configs import get_device_support_flags

        cfg = get_device_support_flags(model).get(cfg_key)
        if isinstance(cfg, bool):
            return cfg
    return False


def _fan_gear_bytes(value) -> tuple[int, int, int] | None:
    """Unpack BS's ``fan_gear`` word into (cooling, aux, chamber) bytes.

    ``DevFan::ParseV1_0``: three fan speeds live in one 32-bit field — byte 0 is
    part cooling, byte 1 the auxiliary fan, byte 2 the chamber fan. Each byte is
    already 0-255, with no gear conversion.

    ⚠️ **This is why an A1 Mini appeared to have three fans.** The slots exist
    whatever the hardware does, and the Mini's firmware fills all three with the
    same number — so setting part cooling to 100 % lit three badges at 100 %.
    The values are real; they simply do not mean three fans.
    """
    try:
        packed = int(value)
    except (TypeError, ValueError):
        return None
    return packed & 0xFF, (packed >> 8) & 0xFF, (packed >> 16) & 0xFF


def _percent_from_byte(value: int) -> int:
    """A 0-255 fan byte as a percentage."""
    return round(max(0, min(255, int(value))) * 100 / 255)


def airduct_parts_effective(state, model: str | None = None) -> dict[int, dict]:
    """The fan inventory, with the old protocol converted to look like the new.

    BS parity: ``DevFan::converse_to_duct``, which ``StatusPanel`` calls whenever
    the printer reports no airduct modes. It builds parts 1/2/3 by hand and sets
    the mode to ``-1``, so one widget can drive both protocols. Without the same
    step here a P1S has an empty ``airduct_parts``, every consumer reads it, and
    the machine ends up with **no fan controls at all** — while the ``M106``
    branch in :meth:`set_fan_speed` sits there unreachable, because part ids only
    ever came from the parts list it is bypassing.

    ⚠️ **The aux and chamber fans are gated on support flags, NOT on whether the
    printer reported a speed for them.** A first attempt here used the reported
    speeds as evidence — ``big_fan1_speed`` is ``None`` until mentioned, so a
    mentioned fan must exist. **Measured false on an A1 Mini**, which has part
    cooling only, ignores g-code aimed at anything else, and still echoed the
    part-cooling percentage into all three fields: setting one fan to 100 % lit
    three badges at 100 %. The fields are published regardless of the hardware,
    so they cannot answer a hardware question. ``support_aux_fan`` /
    ``support_chamber_fan`` can, and both say False for the A1, A1 Mini and A2L.

    ⚠️ We do read them as **two** flags where BS reads one. BS parses both into
    separate fields and then ``GetSupportChamberFan()`` returns
    ``is_support_aux_fan`` — the chamber field it just parsed is never used by
    it. That is a slip in the getter, not a data model: following it would tie a
    chamber fan to an unrelated aux fan.

    Part cooling is added unconditionally, as in BS — every FDM printer has one,
    and a printer that has not reported a speed yet shows 0 %, which is what the
    card already displayed.

    ⚠️ Synthesised parts must NOT be written into ``state.airduct_parts``. That
    dict answers "what did the printer actually send", and
    :meth:`set_fan_speed` picks its wire command from exactly that question —
    invented entries there would make it publish ``set_fan`` to a machine that
    only speaks ``M106``.
    """
    if state.airduct_parts:
        return state.airduct_parts

    parts: dict[int, dict] = {FAN_PART_ID_COOLING: _synthesised_part(state.cooling_fan_speed)}
    if _fan_fitted(state, model, "aux_fan", "support_aux_fan"):
        parts[FAN_PART_ID_AUX] = _synthesised_part(state.big_fan1_speed)
    if _fan_fitted(state, model, "chamber_fan", "support_chamber_fan"):
        parts[FAN_PART_ID_CHAMBER] = _synthesised_part(state.big_fan2_speed)
    return parts


# BS ``AIR_DUCT_NONE``. ``converse_to_duct`` stamps this on a printer whose fans
# it had to synthesise, and everything downstream keys off it.
AIRDUCT_MODE_NONE = -1

# BS ``enum AIR_DUCT``. Naming and the sub-mode gate only — which of these a
# machine actually offers comes from its own ``modeList``, never from this list.
AIRDUCT_COOLING_FILT = 0
AIRDUCT_HEATING_INTERNAL_FILT = 1
AIRDUCT_EXHAUST = 2
AIRDUCT_FULL_COOLING = 3


def airduct_mode_effective(state) -> int | None:
    """The airduct mode, with the old protocol reporting the mode BS gives it.

    ``converse_to_duct`` does not only build the parts — it also sets
    ``curren_mode = -1``, and that value is load-bearing twice over:

    * the fan gate takes its "no lists to consult" branch on it, so a printer
      with no airduct keeps its controls. Without it the mode falls to the
      default ``0``, the lookup misses, and by BS's own rule that is **auto** —
      which would silently take back every control :func:`airduct_parts_effective`
      just restored;
    * the mirrored configs **key their fan names by mode**, and the old-protocol
      names live under ``"-1"``. The P1S config is literally
      ``{"-1": {"3": "Chamber"}}``, so asking with mode ``0`` finds nothing and
      the chamber fan goes unnamed.

    Both were measured, not assumed: the second is visible in
    ``backend/app/data/printers/C12.json``.

    ⚠️ The trigger is **no mode lists**, which is BS's own condition
    (``StatusPanel``: ``if (modes.empty()) converse_to_duct(...)``) — not "no
    parts", which is what a first version keyed on. The two differ exactly when a
    printer has reported its parts but not yet its modes, and there the wrong
    predicate leaves mode ``0``, misses the lookup, and hands back **auto** for
    every fan on the machine.

    Where we do stop short of BS: it *clears* the reported parts in that case and
    rebuilds 1/2/3. We keep them (see :func:`airduct_parts_effective`, which
    synthesises only when there are none), because our two lists arrive in
    separate diff frames and discarding real parts on the frame between them
    would make an X2D's fans flicker into three generic ones and back.
    """
    if state.airduct_modes:
        return state.airduct_mode
    return AIRDUCT_MODE_NONE


def airduct_fan_control(state, part_id: int) -> str:
    """Which of BS's three outcomes applies to this fan in the active mode.

    A mode carries two lists: the parts it forces **off**, and the parts it hands
    over to the user (``ctrl``). BS checks them in that order and treats
    everything left over as **auto** — its ``AirMode`` says so in a comment: *"If
    the fan is not off or ctrl, it will be displayed as auto"*.

    ⚠️ **The middle state is the one we were missing, and it is not cosmetic.**
    Reading only ``off`` meant every auto fan looked controllable: we offered a
    slider, the command went out, and the mode overrode it. On an X2D in Strong
    Cooling that is a control that visibly does nothing. "Forced off by the mode"
    and "driven by the firmware" are also different answers for whoever is
    looking at the card — one is a state, the other is a policy.

    A negative mode id is the old protocol, where BS shows the slider with no
    checks at all: there are no mode lists to consult, so nothing can forbid the
    fan. An unknown mode id is treated the same way — a mode we cannot look up
    must not silently retract a control for hardware the printer is reporting.

    Module-level rather than a client method because the status route needs the
    same answer from a bare ``PrinterState``, and two copies of a rule is how
    this codebase keeps producing half-fixes.
    """
    mode_id = airduct_mode_effective(state)
    if mode_id is None or mode_id < 0:
        return FAN_CTRL
    # ⚠️ A mode we cannot look up is **auto**, not controllable — and that is BS,
    # not a choice of ours. ``AirDuctData::modes`` is a ``std::map`` and BS
    # indexes it with ``operator[]``, which default-constructs a missing entry:
    # empty ``off``, empty ``ctrl``. The part is then in neither list, which is
    # exactly the auto branch. A first version of this returned "controllable"
    # here on the reasoning that BS had no answer. It has one; I had not worked
    # it out.
    mode = (state.airduct_modes or {}).get(mode_id) or {}
    if part_id in (mode.get("off") or []):
        return FAN_OFF
    if part_id not in (mode.get("ctrl") or []):
        return FAN_AUTO
    return FAN_CTRL


def airduct_fan_controllable(state, part_id: int) -> bool:
    """Whether a speed may be published for this fan right now.

    Thin on purpose: the write path needs a yes/no, and the only yes is
    :data:`FAN_CTRL`. ``auto`` used to answer yes here, which is exactly how a
    command reached a fan the mode owns.
    """
    return airduct_fan_control(state, part_id) == FAN_CTRL


class BambuMQTTClient:
    """MQTT client for Bambu Lab printer communication."""

    MQTT_PORT = 8883

    # Class-level cache: serial_number -> False when request topic is known unsupported.
    # Persists across client instances so reconnects don't re-trigger failed subscriptions.
    _request_topic_cache: dict[str, bool] = {}
    # serial_number -> consecutive "died right after subscribing" disconnects.
    # Cleared by an accepted subscription; see _on_disconnect for why one is
    # not enough to convict.
    _request_topic_strikes: dict[str, int] = {}
    # Counter for generating unique MQTT client IDs across instances.
    _client_instance_counter: int = 0

    # Upstream #2582: how long to wait for the AMS telemetry to echo back an
    # assignment before declaring it un-confirmed. The printer re-broadcasts tray
    # state every few seconds (and register_assignment_verification nudges a
    # fresh pushall), so this only has to survive a couple of idle push intervals.
    ASSIGNMENT_VERIFY_TIMEOUT: float = 30.0

    def __init__(
        self,
        ip_address: str,
        serial_number: str,
        access_code: str,
        model: str | None = None,
        on_state_change: Callable[[PrinterState], None] | None = None,
        on_print_start: Callable[[dict], None] | None = None,
        on_print_complete: Callable[[dict], None] | None = None,
        on_ams_change: Callable[[list], None] | None = None,
        on_layer_change: Callable[[int, int], None] | None = None,
        on_macro_complete: Callable[[str, str], None] | None = None,
        on_kprofiles_changed: Callable[[], None] | None = None,
        on_first_status: Callable[[str, str, str, str], None] | None = None,
        on_drying_complete: Callable[[int], None] | None = None,
        on_drying_cycle_end: Callable[[DryingCycleEnd], None] | None = None,
        on_print_running_observed: Callable[[dict], None] | None = None,
        on_finish_photo_moment: Callable[[dict], None] | None = None,
        on_assignment_verified: Callable[[int, int, bool, dict], None] | None = None,
        on_skipped_objects_changed: Callable[[list], None] | None = None,
        on_tray_change: Callable[[int, int], None] | None = None,
        on_usage_event: Callable[[str, str | None, int | None, int], None] | None = None,
        on_feed_event: Callable[[str, int, int, bool], None] | None = None,
        on_observation_gap: Callable[[int, str | None, int], None] | None = None,
        on_lights_report: Callable[[bool], None] | None = None,
        on_kprofile_tables_due: Callable[[list[str]], None] | None = None,
        on_spool_inserted: Callable[[dict], None] | None = None,
        request_topic_refused_firmware: str | None = None,
        on_request_topic_verdict: Callable[[str | None], None] | None = None,
        on_setting_accepted: Callable[[int, int], None] | None = None,
        on_module_report: Callable[[ModuleReport], None] | None = None,
    ):
        self.ip_address = ip_address
        self.serial_number = serial_number
        self.access_code = access_code
        self.model = model
        # One log line per state of ``state.ipcam_dev`` when a capture is skipped for it (camera_capability).
        self.builtin_camera_skip_logged = False
        self.on_state_change = on_state_change
        self.on_print_start = on_print_start
        self.on_print_complete = on_print_complete
        self.on_ams_change = on_ams_change
        self.on_spool_inserted = on_spool_inserted
        # A slot's filament setting the weight follows was accepted (or the slot held it): (ams, tray).
        self.on_setting_accepted = on_setting_accepted
        # The accessories of the printer, by the answer to a ``get_version`` we asked in this
        # connection (spec equipment-wear §2). A request pending in this connection makes the
        # next answer a report; a connect or a disconnect forgets it.
        self.on_module_report = on_module_report
        self._version_request_pending = False
        self._stock_presence_generation = None
        self._stock_presence: dict[tuple[int, int], bool] = {}
        self._stock_presence_bits: str | int | None = None
        self._stock_pending_presence: list[dict] = []
        self._stock_insertion_sequence = 0
        self.on_layer_change = on_layer_change
        self.on_macro_complete = on_macro_complete
        # Fires with the full skipped-object list whenever it grows, from either
        # source: the printer's own ``s_obj`` report (which covers skips made on
        # its screen or from Handy) or our ``skip_objects`` command. The list,
        # not a delta — the consumer records a count, and re-sending the same
        # list must not inflate it. printer_manager wires this to the archive's
        # defective-part counter.
        self.on_skipped_objects_changed = on_skipped_objects_changed
        # Fired on a CHANGE of the chamber light after the first report of a
        # connection, with the new state. The camera-light lease listens
        # (services/camera_light): a change it commanded confirms its "on",
        # any other change ends its ownership of the light.
        self.on_lights_report = on_lights_report
        # #1349: fired when an AMS unit's ``dry_time`` falls from >0 to 0
        # — i.e. the drying cycle just finished (queue-triggered, ambient,
        # or manual). Receives the AMS id of the unit that finished drying.
        self.on_drying_complete = on_drying_complete
        # Fired when a drying cycle's countdown falls to 0, with what was seen
        # of the cycle, so the spools of that unit can be marked as dried.
        self.on_drying_cycle_end = on_drying_cycle_end
        # #1485 follow-up: fired the first time we see RUNNING state in a
        # session WHEN on_print_start was suppressed (BamDude started mid-
        # print, the #1304 first-push guard skipped the start event). Lets
        # main.py capture a fresh timelapse baseline at restart-recovery time
        # so the completion-time snapshot-diff still works. Receives the same
        # payload shape as on_print_start.
        self.on_print_running_observed = on_print_running_observed
        # #1721: fired the moment the printer enters the end-of-print
        # "Filament unloading" phase (stg_cur=22 while progress>=99 or
        # we've hit the last layer / remaining_time<=0). This is the
        # framing #1397 was after — toolhead parked, bed not yet
        # dropped — but reached via a clean state signal instead of
        # the per-layer M622 J1 macros which caused per-layer nozzle
        # parks on slicer profiles with Timelapse Type = Smooth.
        # A FINISH-state fallback below fires this same callback if
        # stage 22 never arrives (cancel mid-print, external-spool-
        # only prints, HMS halt before unload, firmware variants).
        self.on_finish_photo_moment = on_finish_photo_moment
        # Upstream #2582: fired after a spool assignment (ams_filament_setting +
        # extrusion_cali_sel) once the tray's telemetry either confirms the push
        # landed or a timeout elapses without it. Receives
        # ``(ams_id, tray_id, verified: bool, detail: dict)``. Lets the frontend
        # tell the user "loaded" vs "assignment didn't take" instead of the
        # historic fire-and-forget silence that made the AMS/Studio hand-off feel
        # random. See ``_check_assignment_verifications``.
        self.on_assignment_verified = on_assignment_verified
        # Fired for every entry appended to ``state.tray_change_log`` so main.py
        # can mirror it into ``active_print_sessions``. The in-memory log dies
        # with the process, and a long print outliving a restart would otherwise
        # lose the segment boundaries the usage tracker splits on.
        # Receives ``(global_tray_id, layer_num)``.
        self.on_tray_change = on_tray_change
        # Usage-journal events beyond tray changes: ``("runout", kind, tray,
        # layer)`` from the full-ecode detector and ``("spool_loaded", None,
        # tray, layer)`` when a watched slot's RFID uuid changes after a
        # runout. Receives ``(event, kind, global_tray_id, layer_num)``.
        # main.py mirrors these into ``print_usage_events``.
        self.on_usage_event = on_usage_event
        # The runout tail's two journal facts (post-rebuild F-R2): ``("tail_start", origin,
        # layer, after_gap)`` when an emptied AMS reel's tube starts feeding under the
        # external sentinel, ``("feed_return", origin, layer, after_gap)`` when the feed
        # comes back to that tray. ``after_gap`` says the observation was the first after
        # this client joined the print or reconnected — a return seen then may have
        # happened while nobody was watching.
        self.on_feed_event = on_feed_event
        # A gap in BamDude's watch of a running print (G03 §H7): ``(journal generation,
        # subtask_id, layer)`` — the print the gap was noted in and the first layer seen again.
        self.on_observation_gap = on_observation_gap
        # Runout dedup: tray → fired kind, cleared on new print. The firmware
        # repeats HMS codes in every push until the fault clears; the journal
        # wants ONE boundary per tray per print (kind may upgrade
        # pause → autoswitch once, when the backup takes over mid-purge).
        self._runout_fired: dict[int | None, str] = {}
        # ⚠️ ``_runout_fired`` is per-process memory, and the HMS runout status
        # stays active for the WHOLE print — so a client created mid-print would
        # replay every still-active code as a fresh episode at the CURRENT
        # layer. Armed by default (a print that starts under our watch has
        # nothing to recover); the restart-recovery branch below disarms it
        # until the journal has been read back in. See ``seed_runout_fired``.
        self._runout_seeded: bool = True
        # Trays whose runout was fired, mapped to the tray_uuid seen at that
        # moment — a later valid, different uuid means a replacement spool was
        # loaded (one-shot ``spool_loaded`` event).
        self._runout_watch: dict[int, str] = {}
        # Pending read-back verifications, keyed by ``(ams_id, tray_id)``. Each
        # value is the desired end-state we just pushed plus a monotonic deadline.
        # Populated by ``register_assignment_verification``, drained by
        # ``_check_assignment_verifications`` on every AMS push.
        self._pending_assignments: dict[tuple[int, int], dict] = {}
        # Per-AMS previous ``dry_time``, used to detect the falling edge.
        # Seeded lazily as we observe each AMS unit.
        self._previous_dry_times: dict[int, int] = {}
        # Per-AMS (last reported ``dry_time``, monotonic time it last CHANGED):
        # how ``_observe_dry_countdowns`` tells a timer nobody is running from a
        # cycle. Lives with the client, so a recreated client reads a parked
        # timer as active again until the threshold has passed once more.
        self._dry_countdown_seen: dict[int, tuple[int, float]] = {}
        # Per-AMS active-cycle target params (filament + temp) we sent on the
        # last drying start. Bambu does not echo these on the per-tick AMS push
        # — only the dry_time countdown — so we cache what we sent to drive the
        # UI badge. Cleared on stop (mode=0) or when dry_time returns to 0.
        self._drying_targets: dict[int, dict[str, object]] = {}
        # Per-AMS record of the drying cycle a STATUS frame last showed: a key
        # means the unit's countdown has been observed, ``None`` that it was
        # idle, a dict the cycle in progress (highest and last countdown,
        # whether its start was watched, the target we sent for it). See
        # ``_observe_dry_cycles``.
        self._dry_cycles: dict[int, dict[str, object] | None] = {}
        # Units a status frame's unit mask said are gone. Their merged entry is
        # what we remembered, so one is read again only from a frame of its own.
        self._dry_cycle_gone: set[int] = set()
        # Per-AMS monotonic stamp of the last frame of its own that carried
        # ``dry_time``, and the units that were drying when the printer went out
        # of sight (MQTT dropped or went stale, or BamDude switched its plug
        # off), with their countdown and that stamp: the first report of its own
        # after the gap decides how their cycle ended (upstream #3662). The
        # cycle state is kept through the gap, so a network drop mid-cycle loses
        # nothing.
        self._dry_seen_at: dict[int, float] = {}
        self._dry_unseen: dict[int, tuple[int, float]] = {}
        # A P3C's ``device.ht`` named its dryer's countdown (``remain_time``)
        # since the AMS block last read it: an AMS 3P's countdown is that
        # module's, kept between frames, so only this says it was just reported
        # (``_units_carrying_dry_time``).
        self._ht_dry_time_fresh = False
        # BamDude switched the printer's plug off while one of them dried, and
        # the connection dropped after that: the power really went (#3662).
        self._dry_power_cut = False
        self._dry_power_cut_disconnected = False
        # BamDude switched the printer's mains plug off and has not heard the
        # printer since (``printer_manager.mark_printer_offline``): whatever it
        # last showed went with the power. A plug's pending auto-off asks it,
        # so a cycle cut that way is never waited for (``_wait_out_drying``).
        # Set by ``note_power_cut_by_bamdude``; cleared by ``_heard_after_power_cut``.
        self.power_cut_by_bamdude = False
        self._power_cut_marked_at = 0.0  # monotonic
        # How a cycle ended, for its record (``_observe_dry_cycles``), which
        # reads the end after the drying-complete edge has decided it: units
        # whose countdown the edge found cut off while out of sight, and units
        # BamDude sent a stop for that have not been seen to end (upstream #3714).
        self._dry_cut_off: set[int] = set()
        self._drying_stops_sent: set[int] = set()
        # Fires when the printer's K-profile push contains content that
        # differs from the last seen hash — covers MQTT (re)connect (first
        # push fills empty hash), set/edit/delete from extrusion_cali_*
        # commands (printer re-pushes the updated list), and calibration
        # save. printer_manager wires it to a DB sync. Same broadcast
        # twice in a row is a no-op.
        self.on_kprofiles_changed = on_kprofiles_changed
        self._last_kprofiles_hash: str | None = None
        # Fires once per connection with the fitted nozzle diameters, as soon
        # as a push has named one. printer_manager reads those tables through
        # ``get_kprofiles`` (awaited replies, retries) — a callback rather than a
        # publish from here because the MQTT thread cannot await a reply.
        self.on_kprofile_tables_due = on_kprofile_tables_due
        # Fires once, on the first full MQTT status after a fresh connect,
        # so the startup print-reconciliation sweep can close any archive
        # left at 'printing' by a print that finished while BamDude was
        # stopped. printer_manager wires it to reconcile_printer_prints.
        self.on_first_status = on_first_status

        # Stage numbers this printer has reported that STAGE_NAMES has no entry
        # for, so each is reported once rather than on every transition into it.
        self._unnamed_stages_seen: set[int] = set()

        self.state = PrinterState()
        self._routing_lock = threading.RLock()
        self._client: mqtt.Client | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        # Full 16-char ``hms[]`` codes the operator chose to hide on this
        # printer (services/hms_mute). Loaded by the manager before the first
        # push; a code drops out by itself when the printer stops reporting it,
        # and ``on_hms_mute_expired`` tells the manager which ones did.
        self.muted_hms_codes: set[str] = set()
        self.on_hms_mute_expired: Callable[[set[str]], None] | None = None
        self._previous_gcode_state: str | None = None
        self._last_known_run_id: str | None = None
        self._run_id_unresolved = False
        self._run_boundary_generation = 0
        self._print_lineage = str(uuid4())
        self._layer_identity_revision = 0
        self._layer_snapshot_lock = threading.Lock()
        self._layer_snapshot = None
        self._layer_frame_observation = None
        self._pending_start_state = None
        self._pending_start_id = None
        # The firmware's "the task was canceled" echo was seen during this print (see
        # ``_HMS_USER_ACTION_CODES``): a person cancelled it on the printer or in a slicer.
        self._cancel_echo_seen = False
        self._pending_start_total: int | None = None
        self._pending_start_total_blocked = False
        self._retired_run_id = None
        # A start watched from PREPARE/SLICING that has not reached RUNNING (``SetupAttempt``),
        # and the ids of attempts consumed since the last observed RUNNING start: the printer
        # repeats a terminal with its id until the next print begins.
        self._setup_attempt: SetupAttempt | None = None
        self._setup_attempt_hms_frame: SetupAttempt | None = None
        self._consumed_attempt_ids: set[str] = set()
        self._start_observation = None
        self._unproven_observation = None
        self._inflight_recovery_pending = False
        self._inflight_recovery_scheduled = False
        # Last time "device is busy" was cleared off this printer (see
        # _clear_device_busy). Per client, so a reconnect starts fresh.
        self._device_busy_cleared_at: float = 0.0
        self._previous_gcode_file: str | None = None
        self._was_running: bool = False  # Track if we've seen RUNNING state for current print
        self._completion_triggered: bool = False  # Prevent duplicate completion triggers
        self._timelapse_during_print: bool = False  # Track if timelapse was active during this print
        # #1721: one-shot guard so the end-of-print stage-22 detector
        # and the FINISH-state fallback don't both fire on the same
        # print. Reset to False on every print start.
        self._finish_photo_captured: bool = False
        self._last_valid_progress: float = 0.0  # Last non-zero progress (firmware resets on cancel)
        self._last_valid_layer_num: int = 0  # Last non-zero layer (firmware resets on cancel)
        # The layer the previous print ended on, while the print that followed it has not yet
        # reported a layer of its own (upstream a8dd164c7, #3317). Right after a start an H2S
        # sends one frame still carrying it (``layer_num`` 357 with ``mc_percent`` 0, then 0);
        # the observed run boundary has already cleared the old counters by then, so the frame
        # would become THIS print's layer, and the 0 after it this print's last valid layer —
        # a print failing before its first layer was then charged as nearly whole. 0 = unarmed.
        self._stale_layer_num: int = 0
        # The printer state of the last status frame on THIS connection (G03 §H0). Not carried to a
        # replacement client and cleared by ``_on_connect``: unlike ``_previous_gcode_state`` it says
        # what this connection itself saw, so a start boundary without a layer counts as seen only when
        # the connection watched the PREPARE / SLICING before it.
        self._connection_status_state: str | None = None
        self._startup_reconcile_done: bool = False  # one-shot guard for reconcile_printer_prints
        self._is_dual_nozzle: bool = False  # Set when device.extruder.info has >= 2 entries
        # Last suppressed runout-tail (tray, origin) — repeats of the same
        # episode log at DEBUG; the first sighting (and each new episode) at
        # INFO. Cleared on a real tray change and on new-print reset.
        self._last_tail_suppressed: tuple[int, int] | None = None
        # The runout-tail latch (post-rebuild F-R1): the AMS tray whose emptied reel the
        # tube still feeds while tray_now reads the external sentinel, and the layer the
        # episode opened on. Only the feed coming back to that tray (``feed_return``) or
        # a feed from another AMS tray (the backup, an ordinary tray change) closes it —
        # a reel put back into the slot, or our own ams_filament_setting echoing a type,
        # does not: the new reel is in the slot, not in the nozzle.
        self._tail_origin: int | None = None
        self._tail_open_layer: int = 0
        # The journal hold of a print this client joined mid-flight (F-R4). ``None``: this
        # client decided nothing yet, and is held for as long as it has not seen a print
        # run — the first packet's tray branch runs BEFORE its gcode_state is parsed, so
        # a joined print's first tray report must not be journaled against an empty
        # chronology. ``True``: a joined print is running and its seed is awaited
        # (``seed_usage_journal``). ``False``: seeded, or the print started under this
        # client's watch. Held tray observations wait in arrival order and are replayed
        # after the seed; nothing else waits for it.
        self._journal_held: bool | None = None
        self._journal_pending: list[tuple[int, int | None, frozenset[int]]] = []
        self._journal_lock = threading.RLock()
        # One per print this client lineage started or joined: a seed names the print it
        # was computed for, so it can never be applied to the next one.
        self._journal_generation: int = 0
        # The next tray observation of a print is the first after joining it or reconnecting.
        self._journal_after_gap: bool = False
        # A gap waiting for the next status frame (G03 §H7): set by a new client of a running print
        # (``carry_print_lifecycle_from``) or a reconnect of this one (``_on_connect``), holding the
        # print it was noted in — ``(journal generation, subtask_id)``. One per client: a second
        # door before the frame adds none. Separate from ``_journal_after_gap``, whose use by the
        # next ``feed_return`` must not lose the gap.
        self._observation_gap: tuple[int, str | None] | None = None
        # While the journal waits for its seed, its tray reports and the binding changes made
        # meanwhile keep their arrival order (post-rebuild F-R3): each held report gets the next
        # ``_journal_held_seq``; ``note_held_binding_change`` records, per tray, how many reports
        # had arrived, the reel it replaced, the one it put in and the layer then. The replay is
        # not sent fact by fact (post-rebuild F3): it becomes one ``ReplayBatch`` whose facts are
        # named with the reel bound when each happened — a held change, else the seed's binding
        # snapshot (``_replay_bindings``) — and waits in ``_replay_batches`` until the journal
        # takes it (``take_replay_batches``) and writes it whole under its lock.
        self._journal_held_seq = 0
        self._held_changes: dict[int, list[tuple[int, tuple, tuple | None, int | None, int | None]]] = {}
        self._replaying_seq: int | None = None
        self._replay_bindings: dict | None = None
        self._replay_facts: list[ReplayFact] | None = None
        self._replay_batches: list[ReplayBatch] = []
        # The layer of the first held tray report the bound dropped, or None: the replay then
        # states the feed unknown from there instead of joining what is kept to the old log.
        self._journal_lost_from: int | None = None
        # The routing code of the last ``start_print`` that published nothing (None after one that did).
        self.last_start_refusal: str | None = None
        self._last_message_time: float = 0.0  # Track when we last received a message
        self._connect_started_at: float | None = None
        # Count of report-topic messages received since the last (re)connect.
        # Lets check_staleness() distinguish "printer never sent a status
        # report" (typically a wrong / mis-cased serial) from a normal quiet
        # gap mid-session. _zero_report_hint_logged keeps the actionable hint
        # to once per client lifetime so the stale loop doesn't spam it (#1465).
        self._report_messages_since_connect: int = 0
        self._zero_report_hint_logged: bool = False
        # Raw-message fan-out for VP MQTT bridge (non-proxy modes republish the
        # printer's pushes verbatim to slicers connected to a virtual printer).
        # Handlers receive (topic, payload_bytes) before JSON parsing.
        self._raw_message_handlers: list[Callable[[str, bytes], None]] = []
        self._raw_publish_handlers: list[Callable[[str, bytes], None]] = []
        self._disconnection_event: threading.Event | None = None
        self._previous_ams_hash: str | None = None  # Track AMS changes
        # Track external-spool identity changes separately: the AMS hash above is
        # built from AMS units only, so an external-spool-only filament swap would
        # never re-trigger inventory reconciliation (#2575). Covers both wire
        # shapes — ``_process_message`` folds the H2-series ``vir_slot`` into
        # ``raw_data["vt_tray"]`` before the detector runs.
        self._previous_vt_tray_hash: str | None = None

        # Cache AMS firmware/SN from get_version in case it arrives before AMS status
        # Key: ams_id (int). Value: {'sw_ver': str, 'sn': str}
        self._ams_version_cache: dict[int, dict[str, str]] = {}

        # Track which (ams_id, field) warnings have already been emitted this connection
        # so that missing-serial / missing-firmware warnings fire only once per connection.
        self._ams_version_warned: set[tuple[int | str, str]] = set()

        # K-profile command tracking.
        #
        # One entry per in-flight request, keyed by the ``sequence_id`` we send —
        # NOT a single shared slot. Two concurrent requests used to collide: the
        # second overwrote the first's expectation and Event, the first's answer
        # arrived, failed the nozzle comparison, was discarded as a broadcast, and
        # the first caller timed out through all its retries. That is the
        # "Failed to get K-profiles after 3 attempts" seen in logs where the
        # printer had in fact answered correctly both times.
        #
        # Concurrency is not hypothetical: the spool PA-Profil picker fetches
        # every installed nozzle diameter in parallel, so a dual-nozzle printer
        # issues two requests on this client every time that dialog opens.
        #
        # value: (event, expected_nozzle, profiles_or_None). Same shape as
        # ``_ack_listeners`` below, deliberately — one idiom for "await a reply
        # correlated by sequence_id" in this class.
        self._sequence_id = STUDIO_SEQ_START
        self._kprofile_waiters: dict[str, tuple[asyncio.Event, str, list | None]] = {}
        # The printer's calibration table, one bucket per nozzle diameter
        # (upstream #2854). An ``extrusion_cali_get`` response is the complete
        # table for ONE diameter, and the printer answers whoever asks —
        # BambuStudio on the same report topic, the git backup probing
        # 0.2/0.4/0.6/0.8, the spool dialog asking per fitted nozzle. Assigning
        # each answer straight to ``state.kprofiles`` let any one of them stand
        # for the whole printer, and ``sync_printer_kprofiles_to_cache`` then
        # hard-pruned every other nozzle's calibrations with their spool links
        # and notes. A response replaces only its own bucket; ``state.kprofiles``
        # is the union. The history view of the same payload is filed the same way.
        self._kprofiles_by_nozzle: dict[str, list[KProfile]] = {}
        self._cali_history_by_nozzle: dict[str, list] = {}
        # One read of the fitted diameters' tables per connection — see
        # ``_request_fitted_kprofile_tables``. Re-armed in ``_on_connect``, and
        # by ``rearm_fitted_kprofile_tables`` when a table went unanswered.
        self._kprofile_tables_requested = False
        self._kprofile_table_attempts = 0
        # Verdicts on K-profile *writes* (``extrusion_cali_set`` /
        # ``extrusion_cali_del``), keyed by the sequence_id we sent — the printer
        # echoes it back. ``None`` = registered, not yet answered. Filled on the
        # MQTT thread, drained by ``await_cali_ack``. A separate registry from
        # ``_kprofile_waiters`` because a read waits for a payload and a write
        # waits for a verdict; sharing one would make "no profiles" and "no
        # answer" the same value.
        self._pending_cali_acks: dict[str, dict | None] = {}

        # GCode ACK listeners: sequence_id -> (threading.Event, result_dict)
        # Used by macro execute to wait for printer ACK before returning HTTP response
        self._ack_listeners: dict[str, tuple[threading.Event, dict]] = {}
        # Our gcode sequence_id -> paho's message id, so the printer's own
        # acknowledgement can retire that packet from paho's retry queue
        # (see _drop_queued_message). Emptied on connect with the queue itself.
        self._mid_by_sequence: dict[str, int] = {}
        # RFID re-read verdicts (see ``await_rfid_refresh``): ``ams_get_rfid`` answers
        # keyed by the sequence id we sent (``None`` = not answered yet), the legacy
        # gcode's ack listener by its own, and the attempt a route is waiting on, per slot.
        self._pending_rfid_acks: dict[str, dict | None] = {}
        self._rfid_gcode_acks: dict[str, tuple[threading.Event, dict]] = {}
        self._rfid_attempts: dict[tuple[int, int], tuple[str, str]] = {}

        # Xcam hold timers - OrcaSlicer pattern: ignore incoming data for 3 seconds after command
        # Key: module_name, Value: timestamp when command was sent
        self._xcam_hold_start: dict[str, float] = {}
        self._xcam_hold_time: float = 3.0  # Ignore incoming data for 3 seconds after command

        # Captured from a print command, on whichever topic carried it — the
        # slicer's own dispatch on the request topic, or the printer's echo of
        # it on the report topic. Both say what the print was told to use.
        self._captured_ams_mapping: list[int] | None = None
        # ``tray_now`` as the firmware last reported it, before it was made a global tray (an A2L
        # AMS-Lite slot is kept as 24-27): the external-feed rule reads the reported slot (#3832).
        self._reported_tray_now: int = 255
        # Nozzles whose ``snow`` the frame being processed carried itself (``_parse_extruder_position``).
        self._snow_in_frame: frozenset[int] = frozenset()
        # The tray a direct rack's toolhead ``snow`` named last (``_store_direct_rack_snow``); a frame
        # without one places a bare slot of an AMS on a rack input by it (``_direct_rack_fed_ams_tray``).
        self._direct_rack_snow_tray: int | None = None
        # Why the last connection attempt did not produce a connection. Read by
        # ``connection_watchdog`` when a session rebuild fails; None means the
        # attempt has not failed (yet), never "we did not look".
        self._last_connect_error: str | None = None
        # paho retries a lost connection on its own and told nobody when an attempt failed, so a
        # printer that never came back left no trace in the log (upstream #3946). Counted per
        # outage: the first failure is logged with its error, the count when the link comes back.
        self._connect_failures: int = 0
        # ``param`` from that same command: ``Metadata/plate_N.gcode``, i.e. the
        # plate. For a print BamDude did not send this is the only sighting of
        # it before the 3MF has been fetched and read.
        self._captured_print_param: str | None = None
        # The ``project_file`` WE dispatched, per topic that will echo it, so its
        # echo is told from a slicer's (upstream 89ea3376). One-shot, consumed by
        # the first matching frame on each topic — both topics feed
        # ``_handle_project_file_command``, and our dispatch comes back on each.
        self._own_project_file_keys: dict[str, str] = {}

        # True once we've seen (and normalised 16→6) an A2L AMS-Lite unit in the
        # AMS telemetry. Used to globalise the Lite's local ``tray_now`` to
        # 24+slot. See normalize_am_unit_id / a2l_lite_wire_ids.
        self._has_a2l_am_unit: bool = False

        # Request topic subscription tracking
        # Some printer MQTT brokers (e.g. P1S, A1) reject subscriptions to the request
        # topic by killing the TCP connection. We detect this and gracefully degrade.
        # Check class-level cache first so new client instances don't retry known-bad subscriptions.
        # The verdict also survives a restart, on the printer's row, with the firmware it was reached
        # on (``request_topic_refused_firmware``). The firmware is known only once a connection
        # lives, so a stored refusal is trusted for the connect and confirmed -- or forgotten -- when
        # the version report arrives (``_settle_request_topic_verdict``).
        self._request_topic_stored_firmware: str | None = request_topic_refused_firmware or None
        self.on_request_topic_verdict = on_request_topic_verdict
        if self._request_topic_stored_firmware:
            BambuMQTTClient._request_topic_cache.setdefault(self.serial_number, False)
        self._request_topic_supported: bool = BambuMQTTClient._request_topic_cache.get(self.serial_number, True)
        self._request_topic_sub_mid: int | None = None
        self._request_topic_sub_time: float = 0.0
        self._request_topic_confirmed: bool = False

        # Developer mode probe: two-phase detection to avoid false negatives.
        # Phase 1: wait for a "large" status push (len > 30) to confirm printer is ready.
        # Phase 2: wait 5s after connect before sending the probe request.
        self._dev_mode_probed: bool = False
        self._dev_mode_needs_probe: bool = False
        # ams_filament_setting answers a slot weight waits for (G03 §W4): sequence id -> (ams, tray, deadline).
        # Written on the event loop, popped on paho's thread: every walk takes a copy first. Per client: a
        # replaced client's unanswered settings go with it (``carry_print_lifecycle_from`` does not carry
        # them), and the slot's next trigger sends its weight.
        self._settings_awaiting_answer: dict[str, tuple[int, int, float]] = {}
        self._dev_mode_probe_seq: str | None = None
        self._dev_mode_probe_time: float = 0.0
        self._dev_mode_probe_failures: int = 0
        # True while developer_mode=False came from HMS_MQTT_VERIFY_FAILED rather
        # than from the probe. The HMS is a latch, not a level: the printer keeps
        # reporting it until the fault clears, so when a later hms[] arrives
        # without it (user enabled Developer Mode and restarted) we drop back to
        # "unknown" and let the probe re-run, instead of leaving a permanently
        # wrong False behind (#2732).
        self._dev_mode_from_hms: bool = False
        self._connect_time: float = 0.0

        # Set when check_staleness() force-closes the socket to trigger reconnect.
        # Prevents _on_disconnect from redundantly broadcasting state (already done).
        self._stale_reconnecting: bool = False
        # Timestamp of last stale reconnect - prevents rapid-fire socket closes
        # when the frontend polls status faster than paho can reconnect.
        self._last_stale_reconnect: float = 0.0
        # File transfers in flight to this printer (spec direct-print-silent-cancel
        # §4.2). A printer on a weak link goes quiet on MQTT while it swallows a
        # file; a stale reconnect in that window empties the feed cache with the new
        # generation and costs a prepared print its start.
        self._transfers_active: int = 0
        self._transfer_started_at: float = 0.0
        self._transfer_ended_at: float = 0.0

        # Zombie session detection via ams_filament_setting response tracking (#887).
        # The dev-mode probe only runs on first connect; this catches zombie sessions
        # that develop later (telemetry flows but publishes silently fail).
        self._last_ams_cmd_time: float = 0.0  # monotonic time of last published command
        self._ams_cmd_unanswered: int = 0  # consecutive commands with no response

    def carry_print_lifecycle_from(self, prior: "BambuMQTTClient") -> None:
        """Inherit in-flight print-tracking state from a prior client instance.

        ``printer_manager.connect_printer`` destroys and recreates the client
        on every (re)connect — including the stale-watchdog reconnect, which on
        a P1S fires often because its firmware stops publishing while the TCP
        socket stays alive. A fresh client has ``_was_running=False`` and
        ``_previous_gcode_state=None``, so a print that finishes *during* the
        stale window arrives as ``FINISH`` with no tracked RUNNING history:
        ``should_trigger_completion`` cannot fire and the print is silently
        never completed (no archive close, no notification, the queue item
        stays stuck at "printing"). Copying the print-lifecycle flags onto the
        replacement client lets completion detection — and timelapse / usage
        accounting — survive a mid-print reconnect.
        """
        self._previous_gcode_state = prior._previous_gcode_state
        self._last_known_run_id = prior._last_known_run_id
        self._run_id_unresolved = prior._run_id_unresolved
        self._run_boundary_generation = prior._run_boundary_generation
        self._print_lineage = prior._print_lineage
        self._layer_identity_revision = prior._layer_identity_revision
        self._pending_start_state = prior._pending_start_state
        self._pending_start_id = prior._pending_start_id
        self._pending_start_total = prior._pending_start_total
        self._pending_start_total_blocked = prior._pending_start_total_blocked
        self._retired_run_id = prior._retired_run_id
        self._setup_attempt = replace(prior._setup_attempt) if prior._setup_attempt else None
        self._consumed_attempt_ids = set(prior._consumed_attempt_ids)
        self._start_observation = prior._start_observation
        self._unproven_observation = prior._unproven_observation
        self._inflight_recovery_pending = prior._inflight_recovery_pending
        # A queued callback of the retired connection may never run. Reissue
        # the same held generation from the replacement, without re-holding it.
        self._inflight_recovery_scheduled = False
        self._runout_seeded = prior._runout_seeded
        self._runout_fired = dict(prior._runout_fired)
        self._runout_watch = dict(prior._runout_watch)
        self._previous_gcode_file = prior._previous_gcode_file
        self._was_running = prior._was_running
        self._cancel_echo_seen = prior._cancel_echo_seen
        self._completion_triggered = prior._completion_triggered
        self._timelapse_during_print = prior._timelapse_during_print
        # #1721: carry the one-shot finish-photo guard across the swap so a
        # print whose stage-22 edge already fired on the prior client doesn't
        # re-fire (or double-capture) on the replacement.
        self._finish_photo_captured = prior._finish_photo_captured
        self._last_valid_progress = prior._last_valid_progress
        self._last_valid_layer_num = prior._last_valid_layer_num
        self._stale_layer_num = prior._stale_layer_num
        # Re-arm the connect-edge reconcile sweep on every client recreation
        # (#1542 follow-up): a print that finished during a disconnect window —
        # or a firmware ghost-replay that reran the file under a new subtask —
        # is only caught by re-running the sweep after the reconnect. Re-running
        # is idempotent: while the same print is genuinely still RUNNING the
        # sweep classifies it "running" and no-ops, so re-firing after a
        # frequent stale-watchdog reconnect is harmless.
        self._startup_reconcile_done = False
        # The usage journal's derived state (post-rebuild F-R4): the chronology, the origin
        # and an open runout tail survive the swap, or the first report of the new client
        # would be read against nothing. Its first tray report follows the reconnect gap.
        with prior._journal_lock:
            self.state.tray_change_log = list(prior.state.tray_change_log)
            self.state.last_loaded_tray = prior.state.last_loaded_tray
            self._tail_origin = prior._tail_origin
            self._tail_open_layer = prior._tail_open_layer
            self._last_tail_suppressed = prior._last_tail_suppressed
            self._journal_held = prior._journal_held
            self._journal_pending = list(prior._journal_pending)
            self._journal_generation = prior._journal_generation
            self._journal_held_seq = prior._journal_held_seq
            self._held_changes = {tray: list(changes) for tray, changes in prior._held_changes.items()}
            self._replay_batches = list(prior._replay_batches)
            self._journal_lost_from = prior._journal_lost_from
            # The swap is a gap of the print the prior client was on (G03 §H7): its generation and
            # its subtask — this client's state is still empty. A gap the prior had not reported
            # yet is the same gap.
            gap = prior._observation_gap
            if gap is None and prior._was_running:
                gap = (prior._journal_generation, prior.state.subtask_id or None)
            self._observation_gap = gap
        self._journal_after_gap = True
        # A client rebuilt while the printer is still off: it is still a
        # printer BamDude switched off, until it is heard.
        self.power_cut_by_bamdude = prior.power_cut_by_bamdude
        self._power_cut_marked_at = prior._power_cut_marked_at

    @property
    def _sequence_id(self) -> int:
        return self.__sequence_id

    @_sequence_id.setter
    def _sequence_id(self, value: int) -> None:
        """Keep the counter inside the band that identifies our own commands.

        A property rather than a helper method on purpose: every publisher in
        this class already writes ``self._sequence_id += 1`` inline, and that is
        a read-then-write, so the wrap lands here without any of those twenty-odd
        call sites having to know about it. Turning them all into calls to a
        helper would be a wide edit whose only purpose was to reach one branch.

        Wraps to ``STUDIO_SEQ_START + 1``, not to ``STUDIO_SEQ_START`` — 20000 is
        the value ``project_file`` pins, and handing it to an ordinary command
        once every ten thousand publishes would make that print look
        slicer-launched.
        """
        self.__sequence_id = STUDIO_SEQ_START + 1 if value >= STUDIO_SEQ_END else value

    def _is_our_sequence_id(self, raw: object) -> bool:
        """BS ``DevUtil::is_studio_cmd`` — plus its cloud case.

        ``is_cloud_cmd`` is ``seq == 0``, which BS accepts because a cloud-issued
        command is still one the user asked for from Studio. We keep it for the
        same reason: our own ``stop`` publishes ``sequence_id`` "0".
        """
        try:
            seq = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        return seq == 0 or STUDIO_SEQ_START <= seq < STUDIO_SEQ_END

    def _refuse_slot_outside_rack(self, what: str, ams_id: int, tray_id: int) -> bool:
        """A direct rack: a slot its layout does not have (P3C input 247, an AMS 3P slot 7) is not sent.

        Without this the other printers' branches would publish it (a P3C's ``(255, 2)``
        as an H2D external) — only a raw API call reaches here; the routes answer 422.
        """
        layout = self.tray_layout()
        if not layout.direct_rack or layout.accepts_slot(ams_id, tray_id):
            return False
        logger.info("[%s] %s for AMS %s slot %s not sent: no such slot", self.serial_number, what, ams_id, tray_id)
        return True

    def tray_layout(self) -> TrayLayout:
        """How this printer numbers its trays (``utils/tray_ids``), from its live state and model."""
        return TrayLayout.from_state(self.state, self.model)

    @property
    def dual_nozzle(self) -> bool:
        """Two nozzles: the printer listed two extruders (``device.extruder.info``) or its model has them."""
        return self._is_dual_nozzle or is_dual_nozzle_model(self.model)

    @property
    def direct_rack(self) -> bool:
        """Whether this printer has a direct-connected nozzle rack (H3C, P3C): one toolhead, never "two nozzles"."""
        rack_type = getattr(self.state, "direct_rack_type", None)
        if isinstance(rack_type, int) and not isinstance(rack_type, bool):
            return rack_type > 0
        from backend.app.utils.tray_ids import model_is_direct_rack

        # A bare client a test builds may carry no model: no model is no rack.
        return model_is_direct_rack(getattr(self, "model", None))

    def _ams_types(self) -> dict[int, AmsType]:
        """``{unit id: AmsType}`` of the units this printer reports."""
        return dict(self.tray_layout().units)

    @property
    def topic_subscribe(self) -> str:
        return f"device/{self.serial_number}/report"

    @property
    def topic_publish(self) -> str:
        return f"device/{self.serial_number}/request"

    @property
    def report_messages_since_connect(self) -> int:
        """Count of report-topic messages received since the latest (re)connect.

        Exposed for the connection diagnostic so it can distinguish "MQTT
        broker accepted us but the printer never published" (typically a
        wrong / mis-cased serial — #1622) from a healthy bridge that happens
        to be idle right now. Zero immediately after a fresh connect is normal;
        zero after a full status-push cycle is the actionable symptom.
        """
        return self._report_messages_since_connect

    # Maximum time (seconds) without a message before considering connection stale
    STALE_TIMEOUT = 60.0

    @property
    def status_received_at(self) -> float | None:
        """Last received MQTT message, without reconnecting or refreshing it."""
        return self._last_message_time or None

    #: A hold older than this stops hiding silence: a transport that HANGS rather
    #: than crawls must not switch the stale detector off for good. Far above any
    #: real upload (a 50 MB file at 30 KB/s is under half an hour).
    TRANSFER_HOLD_MAX = 45 * 60.0

    def begin_transfer(self) -> None:
        """A file transfer to this printer started: its silence is not staleness until it ends."""
        if self._transfers_active == 0:
            self._transfer_started_at = time.time()
        self._transfers_active += 1

    def end_transfer(self) -> None:
        """…and from here silence is counted again — from now, not from the last message before it."""
        # The end time first: a staleness check on paho's thread landing between
        # the two writes must not see "no transfer" with the old end time.
        self._transfer_ended_at = time.time()
        self._transfers_active = max(0, self._transfers_active - 1)

    def silent_since_transfer(self) -> bool:
        """A transfer to this printer ended and it has said nothing since."""
        return self._transfer_ended_at > 0 and self._last_message_time < self._transfer_ended_at

    def is_stale(self) -> bool:
        """Check if the connection is stale (no messages for too long).

        ⚠️ Not while a file is being transferred to the printer, and not until a
        full ``STALE_TIMEOUT`` after it: measured from the last message alone, the
        first status read after a 100 s upload would reconnect a printer that
        simply had not spoken yet. A dead socket is still paho's keepalive's to
        catch — this only defers the reaction to SILENCE.
        """
        if self._last_message_time == 0:
            return False  # Never received a message yet
        if self._transfers_active and time.time() - self._transfer_started_at <= self.TRANSFER_HOLD_MAX:
            return False
        reference = max(self._last_message_time, self._transfer_ended_at)
        return time.time() - reference > self.STALE_TIMEOUT

    # Minimum seconds between stale reconnect attempts.  Frontend polls
    # status every few seconds - without a cooldown, each poll would
    # force-close the socket before paho has time to reconnect.
    STALE_RECONNECT_COOLDOWN = 30.0

    def check_staleness(self) -> bool:
        """Check staleness and update connected state if stale. Returns True if connected."""
        if self.state.connected and self.is_stale():
            # Don't force-close again if we already did recently - give paho
            # time to reconnect and the printer time to send its first message.
            now = time.time()
            if now - self._last_stale_reconnect < self.STALE_RECONNECT_COOLDOWN:
                return self.state.connected

            logger.warning(
                f"[{self.serial_number}] Connection stale - no message for {now - self._last_message_time:.1f}s, forcing reconnect"
            )
            # A connection that keeps going stale without ever receiving a
            # status report is almost always a wrong or mis-cased serial
            # number — the broker accepts the connection and the subscription
            # regardless, but the printer publishes to device/<real-serial>/
            # report, which is case-sensitive. Surface that once so the user
            # has something actionable instead of an endless reconnect loop.
            # Only meaningful once the *current* session has had time to receive
            # something. ``_report_messages_since_connect`` is reset by
            # ``_on_connect``, so a reconnect landing microseconds before this
            # check leaves it at 0 for reasons that have nothing to do with the
            # serial — which is how a healthy printer gets told to go check its
            # serial number 1 ms after reconnecting (#2732). Requiring
            # STALE_TIMEOUT of silence on this session means the hint fires only
            # when the printer really has published nothing to the topic we
            # subscribed to. A ``_connect_time`` of 0 means we have no timestamp
            # to judge by (never went through ``_on_connect``); fall back to the
            # old unconditional behaviour rather than swallowing the hint.
            session_too_young = self._connect_time > 0 and (time.monotonic() - self._connect_time) < self.STALE_TIMEOUT
            if self._report_messages_since_connect == 0 and not session_too_young and not self._zero_report_hint_logged:
                self._zero_report_hint_logged = True
                logger.warning(
                    "[%s] Connected and subscribed, but the printer has sent zero "
                    "status reports. The most common cause is a wrong or mis-cased "
                    "serial number — the device/<serial>/report MQTT topic is "
                    "case-sensitive. Verify the serial number configured in BamDude "
                    "exactly matches the printer.",
                    self.serial_number,
                )
            self._last_stale_reconnect = now
            self._note_drying_out_of_sight()
            self.state.connected = False
            if self.on_state_change:
                self.on_state_change(self.state)
            # Set flag so _on_disconnect knows this was intentional and skips
            # redundant state broadcast (we already set connected=False above).
            # Route based on caller thread — see force_reconnect_stale_session.
            # check_staleness is normally called from FastAPI handlers (async,
            # gets the hard-reset path) but the router covers paho-thread
            # callers too via socket-close fallback.
            self._stale_reconnecting = True
            self._reset_client_for_reconnect()
        return self.state.connected

    def force_reconnect_stale_session(self, reason: str) -> None:
        """Heal #887/#936/#1136 half-broken session: telemetry keeps arriving
        but our publishes don't reach the printer.

        Two routing paths:

        Async-context callers (background_dispatch dispatch deadline, FastAPI
        handlers via check_staleness) → full client teardown + fresh
        client_id. Wipes paho's client-side QoS 1 queue, which is exactly the
        #1136 reproducer: an unacked ``project_file`` from the broken
        session would otherwise replay on reconnect, mixing stale commands
        into the next dispatch and triggering 0500_4003 SD R/W on the
        printer.

        Paho-network-thread callers (dev-mode probe + ams_filament_setting
        zombie detection inside ``_update_state``) → socket-close fallback.
        There is no running loop on that thread to hand the rebuilt client, so
        the safe pattern there is to close the socket and let paho's own loop
        detect it and auto-reconnect on the same client. That reconnect ends in
        ``_on_connect``, which empties paho's outbox before paho re-sends it,
        so nothing queued on the old link is replayed from those paths either.
        """
        logger.warning("[%s] Forcing MQTT reconnect: %s", self.serial_number, reason)
        self._stale_reconnecting = True
        self.state.connected = False
        if self.on_state_change:
            self.on_state_change(self.state)
        self._reset_client_for_reconnect()

    def _reset_client_for_reconnect(self) -> None:
        """Route between hard-reset and socket-close based on caller thread.

        Hard-reset (preferred) rebuilds the client, and the rebuild needs a
        running loop to hand to ``connect()``. ``asyncio.get_running_loop()``
        answers that and identifies the caller in one go — paho's callback
        thread has no loop; every legitimate hard-reset caller (FastAPI
        handlers, background async tasks) does.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None:
            self._loop = loop
            self._hard_reset_client()
        else:
            self._socket_close_for_reconnect()

    def _hard_reset_client(self) -> None:
        """Tear down the paho client entirely and rebuild it with a fresh
        client_id, so the broker drops the old session and paho's local
        QoS 1 queue is gone. Must NOT be called from paho's network thread.

        Returns as fast as it can build a client: the old one's teardown is
        handed off rather than waited on, because waiting on it is what stopped
        the event loop in upstream #3068. See ``retire_paho_client``.
        """
        old_client = self._client
        self._client = None
        if old_client is not None:
            retire_paho_client(old_client, self.serial_number)
        # Skip reconnect if no asyncio loop is available (test/pre-init).
        if self._loop is None:
            return
        try:
            self.connect(loop=self._loop)
        except Exception as e:
            logger.error("[%s] Hard reset reconnect failed: %s", self.serial_number, e)

    def _socket_close_for_reconnect(self) -> None:
        """Close the underlying socket so paho's loop thread detects the
        broken connection and triggers auto-reconnect on the SAME client
        instance. Safe from paho's own network thread.
        """
        if self._client:
            try:
                sock = self._client.socket()
                if sock:
                    sock.close()
            except Exception:
                pass

    def network_thread_alive(self) -> bool:
        """Is paho's network thread still running for the current client?

        That thread is what reconnects after a drop. Once it has ended nothing reconnects this
        client again, whether or not the printer answers, so ``connection_watchdog`` rebuilds such a
        client even for a printer that is switched off (upstream #3946). paho clears ``_thread``
        when the thread ends.
        """
        thread = getattr(self._client, "_thread", None) if self._client is not None else None
        return thread is not None and thread.is_alive()

    def _on_connect_fail(self, client, userdata):
        """paho could not reopen the connection and retries after its backoff (upstream #3946).

        paho calls this inside its ``except OSError`` around the attempt, so the error is still the
        one being handled. Logged once per outage, at INFO: a printer that is switched off fails
        every attempt until it is switched on. Kept as ``_last_connect_error``, which the watchdog
        names when it rebuilds the session.
        """
        if client is not self._client:
            return  # a retired client's last attempt is not this connection's
        error = sys.exc_info()[1]
        reason = f"{type(error).__name__}: {error}" if error is not None else "no error reported"
        self._last_connect_error = reason
        self._connect_failures += 1
        if self._connect_failures == 1:
            logger.info(
                "[%s] MQTT reconnect attempt failed, retrying until the printer answers: %s",
                self.serial_number,
                reason,
            )

    @_routing_locked
    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            if self._connect_failures:
                logger.info(
                    "[%s] MQTT reconnected after %d failed attempt(s)", self.serial_number, self._connect_failures
                )
            self._connect_failures = 0
            previous_fts = self.state.fila_switch.installed or self.state.fila_switch.authoritative
            self.state.connection_generation = next(_connection_generations)
            self.state.feed_telemetry = FeedTelemetry()
            self.state.fila_switch = FilaSwitchState()
            self.state.fts_pending_confirmation = previous_fts
            self._connection_status_state = None
            if self._was_running:
                # A reconnect during a print is a gap of it (G03 §H7); a new client's first
                # connect already has the one its swap noted.
                with self._journal_lock:
                    if self._observation_gap is None:
                        self._observation_gap = (self._journal_generation, self.state.subtask_id or None)
            self.state.ipcam_dev = None  # this connection has not said yet whether there is a camera
            self.state.sdcard_state_seen = False  # nor whether a card is in: it may have been swapped meanwhile
            self.builtin_camera_skip_logged = False
            self.state.connected = True
            self._heard_after_power_cut()  # its broker answered

            # ⚠️ Anything paho is still retrying was published BEFORE this link
            # dropped, and a command is not state: "change the plate" was right
            # when the print ended and destroys a print eleven hours later.
            # Measured 2026-08-16 — a sweep published at 02:06 was re-delivered
            # at 16:42 and swept the bed mid-print.
            #
            # Nothing depends on redelivery. The requests below are re-issued on
            # every connect; macro sends wait on the printer's own ACK and fail
            # loudly rather than hoping a retry saves them; the reconcile sweep
            # re-arms itself. This sits beside _pending_assignments.clear() for
            # the same reason: state that must not outlive a reconnect.
            #
            # ⚠️ Only on rc == 0. A failed connect is not a connection, and
            # discarding there would throw away commands that never had their
            # chance on a client that may still succeed.
            discarded = _drain_outgoing(client)
            self._mid_by_sequence.clear()
            if discarded:
                logger.warning(
                    "[%s] Discarded %d unacknowledged command(s) on connect — a command that missed "
                    "its moment is cancelled, not delivered late",
                    self.serial_number,
                    discarded,
                )

            self._stale_reconnecting = False  # Clear stale-reconnect flag on successful connect
            # Reset per-connection warning state so warnings fire once per (re)connection
            self._ams_version_warned = set()
            # The first AMS push after a reconnect fires on_ams_change even when nothing in
            # the AMS changed, as on startup, so a spool assigned while the printer was
            # offline gets its slot configured (upstream #3771).
            self._previous_ams_hash = None
            # Reset developer mode probe tracking (don't clear developer_mode itself -
            # it may still be valid from a previous connection, avoids reprobe loop #887)
            self._dev_mode_probed = False
            self._dev_mode_needs_probe = False
            self._dev_mode_probe_seq = None
            self._dev_mode_probe_time = 0.0
            self._dev_mode_probe_failures = 0
            self._connect_time = time.monotonic()
            # NOT reset: _dev_mode_from_hms. The HMS is a property of the printer,
            # not of our session — it survives a reconnect and is cleared only by
            # the printer no longer reporting it (see _apply_mqtt_verify_state).
            self._report_messages_since_connect = 0
            # Reset zombie session detection — fresh session means no commands pending
            self._last_ams_cmd_time = 0.0
            self._ams_cmd_unanswered = 0
            # Drop any assignment verifications that were mid-flight before the
            # reconnect — their deadlines are stale and the tray state we would
            # compare against is about to be re-pushed from scratch (upstream
            # #2582). Dropping is silent (no failure event) on purpose.
            self._pending_assignments.clear()
            # The table may have changed while the link was down: read the
            # fitted diameters again once this connection's first push names them.
            self._kprofile_tables_requested = False
            self._kprofile_table_attempts = 0
            client.subscribe(self.topic_subscribe)
            # Subscribe to request topic for ams_mapping capture (if supported by broker)
            if self._request_topic_supported:
                result, mid = client.subscribe(self.topic_publish)
                if result == mqtt.MQTT_ERR_SUCCESS:
                    self._request_topic_sub_mid = mid
                    self._request_topic_sub_time = time.time()
                    self._request_topic_confirmed = False
                else:
                    logger.warning(
                        "[%s] Failed to send request topic subscription",
                        self.serial_number,
                    )
                    self._refuse_request_topic()
            # Request full status update (includes nozzle info in push_status response)
            self._request_push_all()
            # Request firmware version info -- this connection's first module report.
            self._version_request_pending = False
            self._request_version()
            # Note: get_accessories returns stale nozzle data on H2D, so we don't use it.
            # The correct nozzle data comes from push_status.
            # Prime K-profile request (Bambu printers often ignore first request)
            self._prime_kprofile_request()
            # Immediately broadcast connection state change
            if self.on_state_change:
                self.on_state_change(self.state)
        else:
            # ⚠️ This branch used to be one line: set the flag, say nothing.
            # ``connection_watchdog`` reports ``_last_connect_error`` when a
            # session rebuild fails — and nothing ever wrote it, so five failed
            # rebuilds during a fleet-wide outage all logged "Last connect
            # error: none recorded" and the outage could not be diagnosed from
            # the log at all.
            self._last_connect_error = str(rc)
            logger.warning("[%s] MQTT connect refused: rc=%s", self.serial_number, rc)
            self.state.connected = False

    def _refuse_request_topic(self) -> None:
        """The printer refuses the request-topic subscription: stop asking, and remember it."""
        self._request_topic_supported = False
        BambuMQTTClient._request_topic_cache[self.serial_number] = False
        self._settle_request_topic_verdict(self.state.firmware_version)

    def _settle_request_topic_verdict(self, firmware: str | None) -> None:
        """Bind the refusal to the firmware it was met on, once that firmware is known.

        Called when the version report arrives and when a refusal is decided. A stored refusal of
        another firmware is forgotten -- this process and the row -- so the next connect probes
        again; a refusal met in this process is reported once with its firmware.
        """
        if not firmware:
            return
        stored = self._request_topic_stored_firmware
        if stored and stored != firmware:
            logger.info(
                "[%s] Firmware changed (%s -> %s): the request topic will be probed again on the next connect",
                self.serial_number,
                stored,
                firmware,
            )
            self._request_topic_stored_firmware = None
            self._request_topic_supported = True
            BambuMQTTClient._request_topic_cache.pop(self.serial_number, None)
            BambuMQTTClient._request_topic_strikes.pop(self.serial_number, None)
            self._report_request_topic_verdict(None)
        elif not stored and BambuMQTTClient._request_topic_cache.get(self.serial_number) is False:
            self._request_topic_stored_firmware = firmware
            self._report_request_topic_verdict(firmware)

    def _report_request_topic_verdict(self, firmware: str | None) -> None:
        if self.on_request_topic_verdict is None:
            return
        try:
            self.on_request_topic_verdict(firmware)
        except Exception:  # noqa: BLE001 -- remembering a verdict never costs the connection
            logger.exception("[%s] Could not report the request topic verdict", self.serial_number)

    def _on_subscribe(self, client, userdata, mid, reason_code_list, properties=None):
        """Handle SUBACK responses to detect request topic subscription rejection."""
        if mid == self._request_topic_sub_mid:
            for rc in reason_code_list:
                if rc.is_failure:
                    logger.warning(
                        "[%s] Request topic subscription rejected (code=%d: %s). "
                        "ams_mapping capture from slicer-initiated prints unavailable.",
                        self.serial_number,
                        rc.value,
                        rc.getName(),
                    )
                    self._refuse_request_topic()
                else:
                    logger.info(
                        "[%s] Request topic subscription accepted. "
                        "ams_mapping capture enabled for slicer-initiated prints.",
                        self.serial_number,
                    )
                    self._request_topic_confirmed = True
                    BambuMQTTClient._request_topic_cache[self.serial_number] = True
                    # The subscription was accepted, so whatever killed the
                    # earlier attempts was not this. Strikes are consecutive by
                    # design — otherwise a printer that drops once a month
                    # eventually convicts itself.
                    BambuMQTTClient._request_topic_strikes.pop(self.serial_number, None)
            self._request_topic_sub_mid = None
            self._request_topic_sub_time = 0.0

    @_routing_locked
    def _on_disconnect(self, client, userdata, disconnect_flags=None, rc=None, properties=None):
        # Always unblock disconnect() callers, regardless of whether we suppress
        # the state broadcast below.  disconnect() sets _disconnection_event and
        # waits on it - every callback path must fire it.
        if self._disconnection_event:
            self._disconnection_event.set()
        # An answer that comes after this belongs to no request of the next connection.
        self._version_request_pending = False

        # If we intentionally closed the socket for stale reconnect, don't broadcast
        # another state change - check_staleness() already set connected=False and
        # notified the UI.  Just log and let paho auto-reconnect.
        if self._stale_reconnecting:
            logger.info(
                "[%s] Disconnect callback after stale reconnect (expected), rc=%s",
                self.serial_number,
                rc,
            )
            self._note_drying_out_of_sight(disconnected=True)
            return

        # Ignore spurious disconnect callbacks if we've received a message recently
        # Paho-mqtt sometimes fires disconnect callbacks while the connection is still active.
        # BUT: never suppress error disconnects (keepalive timeout, connection lost, etc.)
        # - only suppress when rc indicates a clean/normal disconnect.
        is_error_disconnect = rc is not None and hasattr(rc, "is_failure") and rc.is_failure
        time_since_last_message = time.time() - self._last_message_time
        if not is_error_disconnect and time_since_last_message < 10.0 and self._last_message_time > 0:
            logger.debug(
                f"[{self.serial_number}] Ignoring spurious disconnect (last message {time_since_last_message:.1f}s ago)"
            )
            return

        self._note_drying_out_of_sight(disconnected=True)

        logger.warning("[%s] MQTT disconnected: rc=%s, flags=%s", self.serial_number, rc, disconnect_flags)

        # Detect if request topic subscription caused the disconnect.
        # If we just subscribed and got disconnected before any SUBACK confirmation,
        # the broker likely killed the connection due to the unauthorized subscription.
        if (
            self._request_topic_sub_time > 0
            and not self._request_topic_confirmed
            and time.time() - self._request_topic_sub_time < 10.0
        ):
            # ⚠️ Two strikes, not one. This cannot tell a broker refusing the
            # subscription from the network dying three seconds later — and
            # during a fleet-wide outage every reconnect dies young, so on
            # 2026-08-21 five printers that were perfectly happy with the
            # request topic had it switched off, permanently, by a network
            # event that had nothing to do with them.
            #
            # A printer that really refuses does it every single time, so it
            # still latches — one reconnect later. A storm does not, because
            # the counter is cleared the moment a subscription is confirmed or
            # a connection lives long enough to prove itself.
            strikes = BambuMQTTClient._request_topic_strikes.get(self.serial_number, 0) + 1
            BambuMQTTClient._request_topic_strikes[self.serial_number] = strikes
            if strikes >= _REQUEST_TOPIC_STRIKES:
                logger.warning(
                    "[%s] Disconnected shortly after request topic subscription %s times. "
                    "Disabling request topic for this printer.",
                    self.serial_number,
                    strikes,
                )
                self._refuse_request_topic()
            else:
                logger.info(
                    "[%s] Disconnected shortly after request topic subscription (%s/%s). "
                    "Keeping it for now — a network drop looks the same from here.",
                    self.serial_number,
                    strikes,
                    _REQUEST_TOPIC_STRIKES,
                )
        self._request_topic_sub_mid = None
        self._request_topic_sub_time = 0.0

        self.state.connected = False
        if self.on_state_change:
            self.on_state_change(self.state)

    @_routing_locked
    def _on_message(self, client, userdata, msg):
        for handler in self._raw_message_handlers:
            try:
                handler(msg.topic, msg.payload)
            except Exception:
                logger.exception(
                    "[%s] raw-message handler crashed for topic=%s",
                    self.serial_number,
                    msg.topic,
                )
        try:
            try:
                raw = msg.payload.decode()
            except UnicodeDecodeError:
                # Some firmware versions (e.g. A1 Mini 01.07.02.00) send payloads
                # with non-UTF-8 bytes. Replace invalid bytes to keep JSON parseable.
                raw = msg.payload.decode(errors="replace")
                logger.warning(
                    "[%s] MQTT payload contained non-UTF-8 bytes (topic=%s, len=%d)",
                    self.serial_number,
                    msg.topic,
                    len(msg.payload),
                )
            payload = json.loads(raw)
            # A recovered link must not refresh cached spools with an unrelated report.
            self._last_message_time = time.time()
            if not self.state.connected:
                previous_fts = self.state.fila_switch.installed or self.state.fila_switch.authoritative
                self.state.connection_generation = next(_connection_generations)
                self.state.feed_telemetry = FeedTelemetry()
                self.state.fila_switch = FilaSwitchState()
                self.state.fts_pending_confirmation = previous_fts
                self.state.ipcam_dev = None  # as on connect: this connection's camera is not known yet
                self.builtin_camera_skip_logged = False
            self.state.connected = True
            self._heard_after_power_cut()

            # Intercept request-topic messages (print commands from slicer/BamDude)
            if msg.topic == self.topic_publish:
                # ⚠️ Recorded BEFORE the early return. This topic carries every
                # command travelling *to* the printer, Bambu Studio's included,
                # and it used to be the one thing an MQTT capture could never
                # show — so "what does Studio actually put in that command?" had
                # no answer from a user's log. Filed as "out" so the direction
                # filter groups it with our own commands rather than with
                # printer telemetry; anything we send lands twice, once on
                # publish and once on the broker's echo, and that pair is itself
                # evidence the command reached the broker.
                self._handle_project_file_command(payload, source="request")
                return

            # Count status reports per connection so check_staleness() can tell
            # "printer never sent a report" apart from a mid-session quiet gap.
            if msg.topic == self.topic_subscribe:
                self._report_messages_since_connect += 1

            self._process_message(payload)
        except json.JSONDecodeError:
            pass  # Ignore non-JSON MQTT messages (e.g. binary or malformed payloads)

    @staticmethod
    def _project_file_key(print_data: dict) -> str:
        """Identity of a ``project_file`` dispatch, for telling ours from a slicer's.

        Sequence id alone cannot — every slicer counts up from the same 20000 —
        so the key also carries the file and where it went, which differ between
        any two real dispatches.
        """
        return "|".join(str(print_data.get(field, "")) for field in ("sequence_id", "file", "url", "subtask_name"))

    def _remember_own_project_file(self, print_data: dict) -> None:
        """Mark the ``project_file`` we are about to publish as ours, on both topics."""
        key = self._project_file_key(print_data)
        self._own_project_file_keys = {"request": key, "report": key}

    def _handle_project_file_command(self, data: dict, *, source: str = "request") -> None:
        """Remember what a ``project_file`` dispatch asked the printer for.

        ⚠️ **Fed by two topics, and on some printers only by the second.** The
        request topic carries the slicer's command as it is sent; the report
        topic carries the printer's echo of that same command, whole, with
        ``result``/``reason`` appended. Measured on hardware (2026-08-21): an X1
        **disconnects** when we subscribe to its request topic, so BamDude
        disables that subscription for it permanently — and the report echo is
        then the only place the mapping is ever visible. It arrived ten seconds
        before the print started, which is comfortably in time.

        Both entry points land here so the two topics cannot drift apart.
        """
        print_data = data.get("print", {})
        if not isinstance(print_data, dict):
            return
        command = print_data.get("command", "")
        if command == "project_file":
            # ⚠️ **Which storage this print went to, from the printer's own
            # dispatch.** ``ftp://<name>`` is the card, which FTPS on 990 serves;
            # ``brtc://emmc/<name>`` is internal storage, which it does not. We
            # write this field ourselves when WE dispatch, but a print launched
            # from a slicer is the case that matters — that is where the answer
            # is otherwise unknowable.
            #
            # ⚠️ Held for the CURRENT print and cleared when it ends, never kept
            # as a standing fact about the printer. Plenty of prints never
            # announce themselves here at all (started from the printer's screen,
            # or picked up after a restart), and on the X1 family we cannot even
            # subscribe to this topic — see ``_request_topic_supported``. A
            # sticky "internal storage" reading would then answer for prints it
            # never saw, on a printer whose files really are on the card.
            url = print_data.get("url")
            if isinstance(url, str) and url:
                self.state.current_project_url = url
                self.state.last_project_url = url
            if "ams_mapping" in print_data:
                mapping = self._resolve_captured_mapping(print_data)
                self._captured_ams_mapping = mapping
                if isinstance(mapping, list):
                    # Keep slot positions and replace non-tray values in the log projection.
                    trays = [tray if type(tray) is int and -1 <= tray <= 255 else None for tray in mapping[:256]]
                    logger.info("[%s] Captured ams_mapping from print command: %s", self.serial_number, trays)
            # ⚠️ ``param`` is the plate, and for a slicer-launched print it is
            # the ONLY place it appears: the printer announces such a print by
            # container name alone (``<name>.gcode.3mf``, no plate in it) and
            # reports no ``gcode_file`` beside it, so the usual two sources are
            # both empty. Same ``Metadata/plate_N.gcode`` shape ``parse_plate_id``
            # already reads.
            param = print_data.get("param")
            if isinstance(param, str) and param:
                self._captured_print_param = param
                if len(param) <= 1024:
                    from backend.app.services.printer_manager import parse_plate_id

                    plate_id = parse_plate_id(param)
                    if plate_id is not None and 1 <= plate_id <= 65535:
                        logger.info("[%s] Captured plate from print command: plate=%d", self.serial_number, plate_id)
            # Diagnostic for upstream #1162 follow-up (X2D + FTS routing): when a
            # slicer-launched project_file passes through, log the dispatch
            # source and print flags together with the mapping logged above.
            # The download URL can be signed. Ours is the job
            # we remembered at dispatch, consumed once per topic — NOT
            # ``sequence_id == "20000"``: slicers count up from that same base,
            # so whichever of their dispatches landed on it was filed as ours
            # (upstream 89ea3376).
            key = self._project_file_key(print_data)
            if self._own_project_file_keys.get(source) == key:
                self._own_project_file_keys.pop(source, None)
            else:
                flags = {
                    key: print_data[key]
                    for key in ("use_ams", "bed_leveling", "flow_cali", "vibration_cali", "layer_inspect", "timelapse")
                    if type(print_data.get(key)) is bool
                }
                logger.info("[%s] External project_file payload: source=%s flags=%s", self.serial_number, source, flags)

    def _resolve_captured_mapping(self, print_data: dict) -> object:
        """A ``project_file``'s ``ams_mapping`` with its external holders named again from its
        own ``ams_mapping2`` (``resolve_external_spools_in_mapping``). The dispatched mapping
        stays the first authority for attribution — this only keeps it from losing WHICH holder.
        An A2L AMS-Lite tray, flat on the wire as its local slot, gets its global id the same way
        (``resolve_lite_trays_in_mapping``), and an AMS-HT tray, which a print started on the printer's
        screen names ``ams_id * 4``, its unit id (``ams_ht_from_flat_mapping``)."""
        flat = resolve_lite_trays_in_mapping(
            ams_ht_from_flat_mapping(print_data.get("ams_mapping")), print_data.get("ams_mapping2")
        )
        if not isinstance(flat, list) or -1 not in flat:
            return flat
        return resolve_external_spools_in_mapping(
            flat,
            print_data.get("ams_mapping2"),
            self._is_dual_nozzle or is_dual_nozzle_model(self.model),
            self.tray_layout(),
        )

    @_routing_locked
    def _process_message(self, payload: dict):
        """Process incoming MQTT message from printer."""
        self.state.feed_telemetry.observe(payload, self.model, self.tray_layout())
        self._snow_in_frame = frozenset()
        status = payload.get("print", payload)
        if self._observation_gap is not None and is_printer_status_frame(status):
            self._report_observation_gap(status)
        # Handle top-level AMS data (comes outside of "print" key)
        # Wrap in try/except to prevent breaking the MQTT connection
        if "ams" in payload:
            try:
                self._handle_ams_data(
                    payload["ams"],
                    presence_is_status=is_printer_status_frame(payload.get("print", payload)),
                    printer_status=payload.get("print", payload),
                )
            except Exception as e:
                logger.error("[%s] Error handling AMS data: %s", self.serial_number, e)

        # Handle xcam data (camera settings and AI detection) at top level
        if "xcam" in payload:
            xcam_data = payload["xcam"]
            logger.debug("[%s] Received xcam data at top level: %s", self.serial_number, xcam_data)
            self._parse_xcam_data(xcam_data)
            # Fire state change callback for top-level xcam (not nested in "print")
            if "print" not in payload and self.on_state_change:
                self.on_state_change(self.state)

        # Handle system responses (accessories info, etc.)
        if "system" in payload:
            system_data = payload["system"]
            logger.debug("[%s] Received system data: %s", self.serial_number, system_data)
            self._handle_system_response(system_data)

        # Firmware operations answer in their own envelope, not under ``print``.
        # BS carries a second copy of the command-error check for exactly this
        # (``DeviceManager.cpp``, the ``j["upgrade"]`` branch) — the same
        # ``err_code``, the same sequence-id test, a different key.
        if "upgrade" in payload:
            upgrade_data = payload["upgrade"]
            if isinstance(upgrade_data, dict) and "command" in upgrade_data:
                self._handle_upgrade_error_reply(upgrade_data)

        # Handle info responses (firmware version info from get_version command)
        if "info" in payload:
            info_data = payload["info"]
            if isinstance(info_data, dict) and info_data.get("command") == "get_version":
                self._handle_version_info(info_data)

        # Parse WiFi signal at top level (some printers send it here)
        if "wifi_signal" in payload:
            wifi_signal = payload["wifi_signal"]
            if isinstance(wifi_signal, (int, float)):
                self.state.wifi_signal = int(wifi_signal)
            elif isinstance(wifi_signal, str):
                try:
                    self.state.wifi_signal = int(wifi_signal.replace("dBm", "").strip())
                except ValueError:
                    pass  # Ignore unparseable wifi_signal strings; field is non-critical

            # Detect ethernet: wifi_signal == -90 is a sentinel for "WiFi disabled/ethernet"
            from backend.app.utils.printer_models import has_ethernet

            if has_ethernet(self.model):
                self.state.wired_network = self.state.wifi_signal == -90

        # Parse developer LAN mode from top-level "fun" field
        # Some firmware versions send "fun" at the top level, others inside "print"
        if "fun" in payload and self.state.developer_mode is None:
            try:
                fun_val = payload["fun"]
                fun_int = fun_val if isinstance(fun_val, int) else int(fun_val, 16)
                new_dev_mode = (fun_int & 0x20000000) == 0
                if new_dev_mode != self.state.developer_mode:
                    self.state.developer_mode = new_dev_mode
                    if self.on_state_change:
                        self.on_state_change(self.state)
            except (ValueError, TypeError):
                pass

        # Motor-noise cali support is derived from the ``fun`` function bitfield,
        # bit 10 (BS DeviceManager.cpp:4385). ``fun`` may arrive at the top level
        # (here) or nested in ``print`` (handled in _update_state); parse both so
        # every model/firmware layout is covered. Whichever message carries
        # ``fun`` last wins — same key, same bit.
        if "fun" in payload:
            try:
                _fun_val = payload["fun"]
                _fun_int = _fun_val if isinstance(_fun_val, int) else int(str(_fun_val), 16)
                self.state.device_cali_support["support_motor_noise_cali"] = bool((_fun_int >> 10) & 0x1)
                # Safety tab support bits (BS): fun bit 12 = open-door check,
                # bit 62 = idle heating protection.
                self.state.print_options.support_open_door = bool((_fun_int >> 12) & 0x1)
                self.state.print_options.support_idle_heating = bool((_fun_int >> 62) & 0x1)
            except (ValueError, TypeError):
                pass

        if "print" in payload:
            print_data = payload["print"]
            # ⚠️ The printer echoes the WHOLE ``project_file`` command back on
            # this topic — every field, plus ``result``/``reason`` — and for a
            # printer whose request topic we cannot hold open, this echo is the
            # only sighting of the slicer's dispatch we will ever get. Same
            # envelope shape, so it goes through the same handler.
            #
            # ⚠️ Only on success. A refused dispatch starts no print, and the
            # capture would then sit there waiting to be attributed to whatever
            # runs next.
            if is_successful_project_file(print_data):
                self._handle_project_file_command(payload, source="report")
            # Handle gcode_line ACK - resolve ACK listener for HTTP wait
            if isinstance(print_data, dict) and print_data.get("command") == "gcode_line" and "result" in print_data:
                seq_id = print_data.get("sequence_id")
                result = print_data.get("result", "")
                reason = print_data.get("reason", "")
                logger.info(
                    "[%s][MACRO] gcode_line ACK: seq=%s, result=%s, reason=%s, macro=%s",
                    self.serial_number,
                    seq_id,
                    result,
                    reason,
                    self.state.macro_executing,
                )
                # ⚠️ The printer has now said "I received this and acted on it",
                # which is better evidence than a broker PUBACK — that only means
                # the hop in between is content. Keeping the packet retriable past
                # this point is not caution; it is a second execution waiting for
                # a disconnect. Applies to a refusal too ("device busy" is still
                # an answer): re-delivering a declined movement command later,
                # when the machine is in a different state, is the hazard itself.
                _retired_mid = self._mid_by_sequence.pop(seq_id, None) if seq_id else None
                if _retired_mid is not None and _drop_queued_message(self._client, _retired_mid):
                    logger.debug(
                        "[%s] Withdrew seq=%s from the retry queue — the printer confirmed it",
                        self.serial_number,
                        seq_id,
                    )
                if seq_id and seq_id in self._ack_listeners:
                    event, result_dict = self._ack_listeners.pop(seq_id)
                    result_dict["success"] = result == "success"
                    result_dict["reason"] = reason
                    event.set()
                    # If ACK failed, clear macro state immediately
                    if result != "success" and self.state.macro_executing:
                        macro_name = self.state.macro_executing
                        self.state.macro_executing = None
                        logger.warning(
                            "[%s][MACRO] Printer rejected GCode, macro '%s' failed", self.serial_number, macro_name
                        )
                        if self.on_macro_complete:
                            self.on_macro_complete(macro_name, "failed")

            # Check if xcam is nested inside print data
            if "xcam" in print_data:
                logger.debug("[%s] Found xcam inside print data: %s", self.serial_number, print_data["xcam"])
                self._parse_xcam_data(print_data["xcam"])

            # Log when we see gcode_state changes
            if "gcode_state" in print_data:
                logger.debug(
                    f"[{self.serial_number}] Received gcode_state: {print_data.get('gcode_state')}, "
                    f"gcode_file: {print_data.get('gcode_file')}, subtask_name: {print_data.get('subtask_name')}"
                )

            # The rack type BEFORE the AMS data: on a direct-connected rack (H3C,
            # P3C) a bare ``tray_now`` is the rack's slot, not a unit's.
            _dev_for_rack = print_data.get("device")
            if isinstance(_dev_for_rack, dict) and "holder" in _dev_for_rack:
                _rack_type = direct_rack_type_from_holder(_dev_for_rack.get("holder"))
                if _rack_type is not None and _rack_type != self.state.direct_rack_type:
                    logger.info("[%s] Nozzle holder reports rack type %s", self.serial_number, _rack_type)
                    self.state.direct_rack_type = _rack_type
            if isinstance(_dev_for_rack, dict):
                self._store_rack_holder_facts(_dev_for_rack)

            # Detect dual-nozzle BEFORE processing AMS data (tray_now disambiguation needs it)
            # device.extruder.info with >= 2 entries only exists on dual-nozzle printers (H2D, H2D Pro).
            # Never on a direct-connected rack: Studio makes it a single-extruder machine
            # whatever the list says (DevExtruderSystem, more than two vir_slot entries).
            if not self._is_dual_nozzle and not self.direct_rack and "device" in print_data:
                dev = print_data.get("device")
                if isinstance(dev, dict):
                    ext_info = dev.get("extruder", {}).get("info", [])
                    if isinstance(ext_info, list) and len(ext_info) >= 2:
                        self._is_dual_nozzle = True
                        logger.info("[%s] Detected dual-nozzle printer from device.extruder.info", self.serial_number)

            # The active nozzle and each nozzle's slot (``snow``) of THIS frame, before its AMS block:
            # a bare ``tray_now`` is resolved against them (upstream e3824097f).
            self._parse_extruder_position(print_data)

            # Handle AMS data that comes inside print key
            if "ams" in print_data:
                try:
                    self._handle_ams_data(
                        print_data["ams"],
                        presence_is_status=is_printer_status_frame(print_data),
                        printer_status=print_data,
                    )
                except Exception as e:
                    logger.error("[%s] Error handling AMS data from print: %s", self.serial_number, e)

            # ``filam_bak`` is the firmware's authoritative grouping for AMS
            # filament backup. It is a list of bitmasks: regular AMS slots are
            # bits 0..15, AMS HT slots 16..23 (global ids 128..135), and A2L
            # slots 24..27. Older single-nozzle firmware puts it at print level.
            if "filam_bak" in print_data:
                _groups = decode_filam_bak_groups(print_data["filam_bak"], self._ams_types())
                if _groups is not None:
                    self.state.ams_backup_groups = {0: _groups}

            # AMS Settings dialog echoes: the printer reflects the most recently
            # accepted ``print_option`` values directly under the ``print`` key.
            # Same hold-timer pattern as the ams.* flags above.
            _ams_echo_now = time.time()
            if "auto_switch_filament" in print_data:
                if (self.state.ams_settings_hold.get("ams_auto_switch_filament", 0) + 3.0) < _ams_echo_now:
                    self.state.ams_auto_switch_filament = bool(print_data["auto_switch_filament"])
            if "air_print_detect" in print_data:
                if (self.state.ams_settings_hold.get("ams_air_print_detect", 0) + 3.0) < _ams_echo_now:
                    self.state.ams_air_print_detect = bool(print_data["air_print_detect"])

            # Printer Settings dialog echoes — direct field echoes for the
            # print_option toggles. Each respects a 3 s hold from
            # printer_settings_hold so a freshly-toggled flag isn't
            # immediately overwritten by the printer's confirm push.
            _ps_now = time.time()
            _ps_ttl = 3.0

            def _ps_hold(flag: str) -> bool:
                ts = self.state.printer_settings_hold.get(flag)
                return ts is not None and (_ps_now - ts) < _ps_ttl

            po = self.state.print_options
            # BS reads several print-option VALUES from home_flag when the named
            # echo is absent — P1/A1-series send only home_flag, not the named
            # fields (DevPrintOptionsParser lines 14-33): auto-recovery bit 4,
            # sound bit 17, filament-tangle bit 20, nozzle-blob bit 24. The named
            # echoes below override where present.
            _hf_val = print_data.get("home_flag")
            if isinstance(_hf_val, int):
                _hfu = _hf_val & 0xFFFFFFFF
                if not _ps_hold("auto_recovery"):
                    po.auto_recovery_step_loss = bool((_hfu >> 4) & 0x1)
                if not _ps_hold("sound_enable"):
                    po.sound_enable = bool((_hfu >> 17) & 0x1)
                if not _ps_hold("filament_tangle"):
                    po.filament_tangle_detect = bool((_hfu >> 20) & 0x1)
                if not _ps_hold("nozzle_blob"):
                    po.nozzle_blob_detect = bool((_hfu >> 24) & 0x1)
                if not _ps_hold("air_print_nonvisual"):
                    po.air_print_nonvisual = bool((_hfu >> 28) & 0x1)  # BS ams_air_print_status
            # BS-parity: the top-level ``cfg`` hex bitfield carries steady-state
            # VALUES for most options (DevPrintOptionsParser cfg part, lines
            # 181-232). X2D-class printers send values here rather than as named
            # fields; P1/A1 use home_flag (above). Each respects its 3 s hold so a
            # just-toggled value isn't clobbered; the named echoes below still
            # override on a fresh set.
            #
            # ⚠️ Status frames only: a ``project_file`` ack echoes the sender's
            # per-job ``cfg`` ("4" / "0"), and decoded here it switched every
            # one of these options OFF after each dispatch (#3040).
            _cfg_val = print_data.get("cfg") if is_printer_status_frame(print_data) else None
            if _cfg_val is not None:
                try:
                    _cfg_int = _cfg_val if isinstance(_cfg_val, int) else int(str(_cfg_val), 16)
                except (ValueError, TypeError):
                    _cfg_int = None
                if _cfg_int is not None:
                    _c = _cfg_int
                    if not _ps_hold("open_door"):
                        po.open_door_check = (_c >> 20) & 0x3
                    if not _ps_hold("idle_heating"):
                        po.idle_heating_protect = (_c >> 32) & 0x3
                    if not _ps_hold("auto_recovery"):
                        po.auto_recovery_step_loss = bool((_c >> 16) & 0x1)
                    if not _ps_hold("sound_enable"):
                        po.sound_enable = bool((_c >> 22) & 0x1)
                    if not _ps_hold("filament_tangle"):
                        po.filament_tangle_detect = bool((_c >> 23) & 0x1)
                    if not _ps_hold("nozzle_blob"):
                        po.nozzle_blob_detect = bool((_c >> 24) & 0x1)
                    if not _ps_hold("save_remote_to_storage"):
                        po.save_remote_to_storage = (_c >> 19) & 0x1
                    if not _ps_hold("purify_air"):
                        po.air_purification = (_c >> 36) & 0x3
                    if not _ps_hold("snapshot"):
                        po.snapshot_enabled = ((_c >> 38) & 0x3) == 2
                    if not _ps_hold("smart_nozzle_blob"):
                        po.nozzle_blob_v2 = (_c >> 43) & 0x3  # 0 off / 1 on / 2 auto
                    if not _ps_hold("ai_monitoring"):
                        po.ai_monitoring_sensitivity = {0: "never_halt", 1: "low", 2: "medium", 3: "high"}.get(
                            (_c >> 13) & 0x3
                        )

            # Accumulate per-option support (BS DevPrintOptionsParser parity).
            self._parse_print_option_support(print_data)

            self._latch_flow_type_flags(print_data)
            self._latch_ams_np(print_data)
            if "auto_recovery" in print_data and not _ps_hold("auto_recovery"):
                po.auto_recovery_step_loss = bool(print_data["auto_recovery"])
            if "sound_enable" in print_data and not _ps_hold("sound_enable"):
                po.sound_enable = bool(print_data["sound_enable"])
            if "filament_tangle_detect" in print_data and not _ps_hold("filament_tangle"):
                po.filament_tangle_detect = bool(print_data["filament_tangle_detect"])
            if "nozzle_blob_detect" in print_data and not _ps_hold("nozzle_blob"):
                po.nozzle_blob_detect = bool(print_data["nozzle_blob_detect"])
            if "build_plate_marker_detect" in print_data and not _ps_hold("plate_type"):
                po.plate_type_detect = bool(print_data["build_plate_marker_detect"])
            if "plate_align_check" in print_data and not _ps_hold("plate_align"):
                po.plate_align_check = bool(print_data["plate_align_check"])
            if "air_purification" in print_data and not _ps_hold("purify_air"):
                po.air_purification = int(print_data["air_purification"])
            if "xcam_door_open_check" in print_data and not _ps_hold("open_door"):
                po.open_door_check = int(print_data["xcam_door_open_check"])
            if "xcam__save_remote_print_file_to_storage" in print_data and not _ps_hold("save_remote_to_storage"):
                po.save_remote_to_storage = int(print_data["xcam__save_remote_print_file_to_storage"])

            # Handle vir_slot (H2-series external spool data) - list of external trays
            # Process vir_slot FIRST so it takes priority over vt_tray
            external_trays = None
            if "vir_slot" in print_data:
                vir_slot = print_data["vir_slot"]
                if isinstance(vir_slot, list) and vir_slot:
                    dual_nozzle = self._is_dual_nozzle or is_dual_nozzle_model(self.model)
                    # A direct rack keys each of its inputs by id (Studio): 255 is
                    # PrintTool 1's, never folded onto 254, and a delta of one input
                    # leaves the others.
                    direct_rack = self.direct_rack
                    # Fix: single-nozzle printers (X1C, P1S, A1) report their single
                    # external slot with id=255 in vir_slot, but tray_now=254 when active.
                    # Remap id=255→254 for single-slot printers so active detection works.
                    # Dual-nozzle (H2D) has 2 slots: id=254 (Ext-L) and id=255 (Ext-R).
                    # A dual-nozzle report can contain just Ext-R: the slot
                    # count in a delta cannot tell us which machine sent it.
                    if (
                        len(vir_slot) == 1
                        and isinstance(vir_slot[0], dict)
                        and str(vir_slot[0].get("id", "")) == "255"
                        and not dual_nozzle
                        and not direct_rack
                    ):
                        vir_slot = [{**vir_slot[0], "id": "254"}]
                    self.state.raw_data["vt_tray"] = _merge_vt_tray(
                        self.state.raw_data.get("vt_tray"),
                        vir_slot,
                        preserve_other_slots=dual_nozzle or direct_rack,
                    )
                    external_trays = vir_slot

            # Handle vt_tray (virtual tray / external spool) data
            # Only use vt_tray if vir_slot is NOT in this message AND we don't already
            # have vir_slot data (H2-series sends vt_tray as a single active spool dict
            # which would overwrite the correct multi-slot vir_slot data)
            if "vt_tray" in print_data and "vir_slot" not in print_data:
                vt_tray = print_data["vt_tray"]
                existing = self.state.raw_data.get("vt_tray")
                # Don't let a single-spool vt_tray dict overwrite multi-slot vir_slot data
                if isinstance(vt_tray, dict) and isinstance(existing, list) and len(existing) > 1:
                    pass  # Keep the vir_slot data
                elif isinstance(vt_tray, (dict, list)):
                    if isinstance(vt_tray, dict):
                        vt_tray = [vt_tray]
                    self.state.raw_data["vt_tray"] = _merge_vt_tray(existing, vt_tray)
                    external_trays = vt_tray

            # The AMS change-hash in _handle_ams_data sees AMS units only, and
            # _handle_ams_data already ran above — so a change to the external
            # spool alone (swapping generic TPU for generic ABS on the printer)
            # never re-triggers on_ams_change, leaving a stale inventory
            # assignment on the ams_id=255 slot (#2575). Detect external-spool
            # identity changes here and fire the same callback. Placed after BOTH
            # the vir_slot and vt_tray stores above so the H2-series shape (and
            # its 255->254 single-slot id remap) is already normalised into
            # raw_data["vt_tray"]. Wrapped like the two _handle_ams_data call
            # sites so a callback fault can't break the MQTT message loop.
            try:
                self._maybe_trigger_external_spool_change()
            except Exception as e:
                logger.error("[%s] Error detecting external-spool change: %s", self.serial_number, e)

            if external_trays and self._pending_assignments and is_printer_status_frame(print_data):
                self._check_assignment_verifications(external_trays=external_trays)

            # Parse ams_status directly from print data (NOT from print.ams)
            # ams_status is a combined value: lower 8 bits = sub status, bits 8-15 = main status
            # Main status: 0=idle, 1=filament_change, 2=rfid_identifying, 3=assist, 4=calibration
            # Sub status (when main=1): 2=heating, 3=AMS feeding, 4=retract, 6=push, 7=purge
            if "ams_status" in print_data:
                raw_ams_status = print_data["ams_status"]
                if isinstance(raw_ams_status, str):
                    try:
                        self.state.ams_status = int(raw_ams_status)
                    except ValueError:
                        self.state.ams_status = 0
                else:
                    self.state.ams_status = raw_ams_status if raw_ams_status is not None else 0

                # Compute main and sub status
                self.state.ams_status_sub = self.state.ams_status & 0xFF
                self.state.ams_status_main = (self.state.ams_status >> 8) & 0xFF

                # Log when ams_status changes (for filament change tracking debug)
                logger.debug(
                    f"[{self.serial_number}] ams_status: {self.state.ams_status} "
                    f"(main={self.state.ams_status_main}, sub={self.state.ams_status_sub})"
                )

            # Check for K-profile response (extrusion_cali)
            if "command" in print_data:
                cmd = print_data.get("command")
                logger.debug("[%s] Received command response: %s", self.serial_number, cmd)
                if isinstance(cmd, str) and logger.isEnabledFor(logging.DEBUG):
                    fields = _command_report_fields(cmd, print_data)
                    if fields:
                        logger.debug("[%s]   fields: %s", self.serial_number, json.dumps(fields))
                # One router for every command's verdict, ahead of the per-command
                # branches below. BS runs the same check once for all commands
                # (DeviceManager.cpp, guarded by is_studio_cmd/is_cloud_cmd)
                # rather than teaching each sender to read its own reply.
                self._handle_command_error_reply(print_data)
                if cmd == "set_ctt":
                    self._handle_set_ctt_reply(print_data)
                elif cmd in ("extrusion_cali_set", "extrusion_cali_del"):
                    self._route_ack(print_data)
                elif cmd in ("extrusion_cali_sel", "ams_filament_setting"):
                    if cmd == "ams_filament_setting":
                        self._weight_after_setting(print_data)
                    # ⚠️ A REFUSED ams_filament_setting is the printer's verdict
                    # on a write the user just made, and at DEBUG it never
                    # reached a support bundle: six manual Configure Slot
                    # attempts on an X1C each returned success, the read-back
                    # each time still showed the previous profile, and there was
                    # no record of what the printer had said about any of them.
                    #
                    # Promoted only on a NON-success, unlike the drying reply
                    # below: every spool assignment and every K-profile re-apply
                    # sends one of these, so promoting each ack would bury the
                    # interesting line under the routine ones.
                    #
                    # ⚠️ The developer-mode probe is excluded. It sends this
                    # exact command to the external slot precisely to watch it
                    # be refused on P1 firmware, so its failure is a reading,
                    # not a fault, and promoting it would put an alarming line
                    # in every P1 bundle on every reconnect. Matched by sequence
                    # id, which a user command cannot collide with: those publish
                    # "0", or — a setting a slot weight follows (G03 §W4) — the
                    # next number of the same counter the probe takes its own
                    # from. This runs before the probe handler below clears the seq.
                    result = print_data.get("result")
                    is_dev_mode_probe = (
                        self._dev_mode_probe_seq is not None
                        and print_data.get("sequence_id") == self._dev_mode_probe_seq
                    )
                    if (
                        cmd == "ams_filament_setting"
                        and not is_dev_mode_probe
                        and isinstance(result, str)
                        and result.lower() != "success"
                    ):
                        _log_command_verdict(self.serial_number, print_data, "refused")
                elif cmd == "ams_filament_drying":
                    # Drying replies are infrequent and useful in an INFO-level bundle.
                    _log_command_verdict(self.serial_number, print_data)
                elif cmd == "set_filament_weight":
                    # One per fill at most: the printer's verdict on the slot weight it was sent.
                    _log_command_verdict(self.serial_number, print_data)
                elif cmd == "ams_get_rfid":
                    self._route_rfid_ack(print_data)
                # Check for developer mode probe response
                if (
                    cmd == "ams_filament_setting"
                    and self._dev_mode_probe_seq is not None
                    and print_data.get("sequence_id") == self._dev_mode_probe_seq
                ):
                    self._handle_dev_mode_probe_response(print_data)
                # Track user-initiated ams_filament_setting responses (#887
                # zombie detection). Reset both the timer AND the unanswered
                # counter on ANY response — the response proves the channel is
                # alive, so the counter must not stay armed even when the
                # watchdog already zeroed `_last_ams_cmd_time` on a previous
                # tick. The original `and self._last_ams_cmd_time > 0` guard
                # caused #1164: one sluggish response (>10s) would set the
                # counter to 1 and zero the timer; the late response arrived
                # but was ignored by this branch (timer is 0); the counter
                # stayed at 1 indefinitely; the very next slow response —
                # possibly hours later, on a totally unrelated command —
                # would take it to 2 and force-reconnect, surfacing as
                # "filament config doesn't reach the printer ~6 changes in".
                elif cmd == "ams_filament_setting":
                    self._last_ams_cmd_time = 0.0
                    self._ams_cmd_unanswered = 0
            # A K-profile query echoes the nozzle diameter it was ASKED for at
            # the top level of its reply. ``_update_state`` reads a top-level
            # ``nozzle_diameter`` as the installed hardware, so feeding these
            # replies to it overwrites the real nozzle with whichever size was
            # last queried (upstream #2663). ``git_backup`` sweeps
            # 0.2/0.4/0.6/0.8 in turn, so the printer ended up recorded as 0.8
            # until the next status push — and ``print_scheduler``'s nozzle
            # mismatch gate (#1899) then refused to dispatch, failing prints
            # with a bogus "printer has 0.8mm".
            #
            # Both query commands are guarded, not just the one upstream fixed:
            # ``extrusion_cali_query_result`` publishes ``nozzle_diameter`` too
            # (see its payload), so its reply carries the same echo — the
            # automatic PA calibration reads its result through it.
            #
            # Neither reply carries status telemetry, so nothing is lost by
            # skipping the state update. The nozzle comes from push_status
            # alone, the same conclusion ``_handle_system_response`` reached
            # about ``get_accessories``.
            cali_query_reply = print_data.get("command") in (
                "extrusion_cali_get",
                "extrusion_cali_get_result",
                # Studio's flow-rate result carries ``nozzle_diameter`` the same way.
                "flowrate_get_result",
            )

            if "command" in print_data and print_data.get("command") == "extrusion_cali_get":
                self._handle_kprofile_response(print_data)
                # Also mirror the same payload into Plan-1 cali history
                # (PACalibHistoryEntry list) for the Filament Calibration
                # History modal. KProfile stays the source of truth for the
                # legacy K-profiles UI; this is the new typed view.
                self._handle_extrusion_cali_history(print_data)

            if "command" in print_data and print_data.get("command") == "extrusion_cali_get_result":
                self._handle_extrusion_cali_get_result(print_data)

            if "command" in print_data and print_data.get("command") == "flowrate_get_result":
                self._handle_flowrate_get_result(print_data)

            if not cali_query_reply:
                self._update_state(print_data)

        # Modern upgrade-kit support can arrive at the top level. Apply it after
        # the nested legacy home_flag so the newer fun bit wins in one frame.
        if "fun" in payload and ("print" not in payload or is_printer_status_frame(payload["print"])):
            fun = parse_hex_bitfield(payload["fun"])
            if fun is not None:
                supported = bool((fun >> 14) & 1)
                if self.state.upgrade_kit_supported != supported:
                    self.state.upgrade_kit_supported = supported
                    if self.on_state_change:
                        self.on_state_change(self.state)

        # Backup groups are remembered per slot while it holds filament, so a
        # pinned slot that ran dry still knows its twins (backup_group_memory).
        from backend.app.services import backup_group_memory

        backup_group_memory.observe(
            self.serial_number, self.state.ams_backup_groups, self.state.feed_telemetry.loaded_source_ids()
        )

    def _handle_system_response(self, data: dict):
        """Handle system responses including accessories info.

        Note: get_accessories returns stale/incorrect nozzle_type data on H2D.
        The correct nozzle data comes from push_status, so we don't update
        nozzle type/diameter from get_accessories. We just log the response
        for debugging purposes.
        """
        command = data.get("command")

        if command == "get_accessories":
            # Log response for debugging - but DON'T use it to update nozzle data
            # because it returns stale values (e.g., 'stainless_steel' when the
            # actual nozzle is 'HH01' hardened steel high-flow)
            logger.debug("[%s] Accessories response (not used for nozzle data): %s", self.serial_number, data)

    def _handle_version_info(self, data: dict):
        """Handle version info response from get_version command.

        Parses firmware version from the 'ota' module in the module list.
        Also extracts AMS unit firmware versions from AMS modules and stores
        them on the corresponding AMS unit in raw_data so the status route can
        expose them to the frontend.

        AMS module naming conventions (numeric suffix is the AMS unit ID):
        - ``ams/<id>``  – original AMS
        - ``n3f/<id>``  – AMS 2 Pro (H2D Pro and similar)
        - ``n3s/<id>``  – AMS HT (H2D Pro and similar)

        Message format:
        {
            "command": "get_version",
            "module": [
                {"name": "ota", "sw_ver": "01.08.05.00"},
                {"name": "rv1126", "sw_ver": "00.00.14.74"},
                {"name": "ams/0", "sw_ver": "00.00.06.96", "sn": "ABC123"},
                {"name": "n3f/0", "sw_ver": "03.00.21.29", "sn": "19C06A552504488"},
                {"name": "n3s/128", "sw_ver": "03.00.21.29", "sn": "19F06A561801096"},
                ...
            ]
        }
        """
        modules = data.get("module", [])
        if not isinstance(modules, list):
            return

        state_changed = False
        for module in modules:
            if not isinstance(module, dict):
                continue
            if module.get("name") == "ota":
                version = module.get("sw_ver")
                if version:
                    old_version = self.state.firmware_version
                    self.state.firmware_version = version
                    if old_version != version:
                        logger.info("[%s] Firmware version: %s", self.serial_number, version)
                    self._settle_request_topic_verdict(version)
                    state_changed = True
                break

        # Extract AMS unit firmware versions from AMS modules.
        # See module-level _AMS_MODULE_PREFIXES for supported naming conventions.
        # Always cache regardless of whether AMS data has arrived yet - get_version
        # often arrives before the first push_status, so caching must be unconditional.
        ams_raw = self.state.raw_data.get("ams")
        for module in modules:
            if not isinstance(module, dict):
                continue
            name = module.get("name", "")
            if not any(name.startswith(prefix) for prefix in _AMS_MODULE_PREFIXES):
                continue
            try:
                ams_id = normalize_am_unit_id(int(name.split("/", 1)[1]))
            except (ValueError, IndexError):
                continue
            sw_ver = module.get("sw_ver", "")
            sn = module.get("sn", "")

            # Extract module type from prefix (e.g. "ams/0" → "ams", "n3f/0" → "n3f")
            module_type = name.split("/", 1)[0]

            # Always cache so _apply_ams_version_cache can apply it when AMS data arrives
            if sw_ver or sn or module_type:
                self._ams_version_cache[ams_id] = {"sw_ver": sw_ver, "sn": sn, "module_type": module_type}
                state_changed = True

            # Also directly update any AMS unit already present in raw_data
            if ams_raw and isinstance(ams_raw, list):
                for ams_unit in ams_raw:
                    if not isinstance(ams_unit, dict):
                        continue
                    try:
                        unit_id = int(ams_unit.get("id")) if ams_unit.get("id") is not None else None
                    except (ValueError, TypeError):
                        unit_id = None
                    if unit_id == ams_id:
                        if sw_ver:
                            ams_unit["sw_ver"] = sw_ver
                            logger.debug("[%s] AMS %s firmware: %s", self.serial_number, ams_id, sw_ver)
                        # Only set sn from version info if not already present in AMS data
                        if sn and not ams_unit.get("sn"):
                            ams_unit["sn"] = sn
                        if module_type:
                            ams_unit["module_type"] = module_type
                        break

        # Full module inventory for the Printer Settings → Add-ons tab: keep the
        # printer body + every accessory that advertises a display name
        # (``product_name``) — AMS units, filament buffer/hub, exhaust fan, etc.
        # Internal control boards (mc/th/ap/smc/ixmj/…) report an empty
        # product_name and are dropped. Mirrors what BS lists on Update Device.
        addon_modules: list[ModuleInfo] = []
        for module in modules:
            if not isinstance(module, dict):
                continue
            product_name = str(module.get("product_name", "") or "").strip()
            if not product_name:
                continue
            addon_modules.append(
                ModuleInfo(
                    name=str(module.get("name", "") or ""),
                    product_name=product_name,
                    hw_ver=str(module.get("hw_ver", "") or ""),
                    sw_ver=str(module.get("sw_ver", "") or ""),
                    serial=str(module.get("sn", "") or ""),
                )
            )
        if addon_modules:
            self.state.modules = addon_modules
            state_changed = True

        # Trigger state change callback AFTER both loops so AMS sn/sw_ver are
        # included in the broadcast (not just the printer firmware version).
        if state_changed and self.on_state_change:
            self.on_state_change(self.state)

        # The answer to our own request in this connection is the accessories' report (spec
        # equipment-wear §2); any other answer -- unasked, or a second one -- reports nothing.
        if self._version_request_pending:
            self._version_request_pending = False
            if self.on_module_report is not None:
                self.on_module_report(self._module_report(modules))

        # Warn if any AMS unit is still missing serial number or firmware version
        # after processing the version info response. Warn only once per connection
        # to avoid repeated noise on older firmware that doesn't report these fields.
        if ams_raw and isinstance(ams_raw, list):
            for ams_unit in ams_raw:
                if not isinstance(ams_unit, dict):
                    continue
                ams_id = ams_unit.get("id", "?")
                if not ams_unit.get("sn") and not ams_unit.get("serial_number"):
                    key = (ams_id, "sn")
                    if key not in self._ams_version_warned:
                        self._ams_version_warned.add(key)
                        logger.warning(
                            "[%s] AMS unit %s: serial number not available in version info",
                            self.serial_number,
                            ams_id,
                        )
                if not ams_unit.get("sw_ver"):
                    key = (ams_id, "sw_ver")
                    if key not in self._ams_version_warned:
                        self._ams_version_warned.add(key)
                        logger.warning(
                            "[%s] AMS unit %s: firmware version not available in version info",
                            self.serial_number,
                            ams_id,
                        )

    def _module_report(self, modules: list) -> ModuleReport:
        """The accessories of an answer: modules with a display name, the printer body (``ota``,
        or the printer's own serial) left out."""
        reported = []
        for module in modules:
            if not isinstance(module, dict):
                continue
            name = str(module.get("name", "") or "")
            if name == "ota" or not str(module.get("product_name", "") or "").strip():
                continue
            serial = str(module.get("sn", "") or "").strip() or None
            if serial is not None and serial.upper() == str(self.serial_number or "").strip().upper():
                continue
            reported.append(ReportedModule(name=name, serial=serial, ams_unit=_module_ams_unit(name)))
        return ModuleReport(modules=tuple(reported))

    def _apply_ams_version_cache(self, ams_list: list) -> None:
        """Apply cached AMS firmware/SN (from get_version) onto an AMS list in-place.

        get_version may arrive before pushall/AMS status, and AMS unit IDs may be
        strings in MQTT payloads. This helper normalizes IDs and fills missing
        sw_ver/sn fields without overwriting values already present.
        """
        if not ams_list or not isinstance(ams_list, list):
            return
        cache = self._ams_version_cache
        if not cache:
            return
        for unit in ams_list:
            if not isinstance(unit, dict):
                continue
            raw_id = unit.get("id")
            try:
                unit_id = int(raw_id) if raw_id is not None else None
            except (ValueError, TypeError):
                unit_id = None
            if unit_id is None:
                continue
            cached = cache.get(unit_id)
            if not cached:
                continue
            sw_ver = cached.get("sw_ver") or ""
            sn = cached.get("sn") or ""
            if sw_ver and not unit.get("sw_ver"):
                unit["sw_ver"] = sw_ver
            # Only set sn if not already present in AMS data
            if sn and not unit.get("sn") and not unit.get("serial_number"):
                unit["sn"] = sn
            module_type = cached.get("module_type") or ""
            if module_type and not unit.get("module_type"):
                unit["module_type"] = module_type

    def _apply_xcam_support(self, xcam: dict) -> None:
        """BS: ai_monitoring + buildplate-type support = xcam has ``cfg``;
        buildplate-mark support = xcam has ``buildplate_marker_detector``
        (DevPrintOptionsParser lines 42/82/113). Only turns support ON (BS never
        clears these in the xcam branch)."""
        sup = self.state.print_option_support
        if "cfg" in xcam:
            sup["ai_monitoring"] = True
            sup["plate_type"] = True
        if "buildplate_marker_detector" in xcam:
            sup["plate_mark"] = True

    def _parse_print_option_support(self, data: dict) -> None:
        """Mirror BS ``DevPrintOptionsParser::ParseDetectionV1_0`` +
        ``DevConfig::ParsePrintOptionsConfig`` — accumulate each option's
        is_support into ``state.print_option_support``. Sources are applied in BS
        order (home_flag → xcam → cfg → fun → named bools → fun2); later sources
        override earlier. Each source is only read when the printer sent it, so a
        sparse P1-series push leaves modern-only options untouched (default off in
        compute_printer_supports)."""
        sup = self.state.print_option_support

        _hx = parse_hex_bitfield

        hf = data.get("home_flag")
        if isinstance(hf, int):
            u = hf & 0xFFFFFFFF
            sup["sound"] = bool((u >> 18) & 1)
            sup["filament_tangle"] = bool((u >> 19) & 1)
            sup["nozzle_blob"] = bool((u >> 25) & 1)
            sup["air_print_nonvisual"] = bool((u >> 29) & 1)  # BS is_support_air_print_detection
            if is_printer_status_frame(data):
                self.state.upgrade_kit_supported = bool((u >> 27) & 1)
                self.state.upgrade_kit_installed = bool((u >> 26) & 1)

        xcam = data.get("xcam")
        if isinstance(xcam, dict):
            self._apply_xcam_support(xcam)

        # Status frames only: a ``project_file`` ack carries the sender's per-job
        # cfg, and read here it declared "store sent files" supported on the P1
        # and A1 families, which send no cfg of their own (#3040).
        cfg = _hx(data.get("cfg")) if is_printer_status_frame(data) else None
        if cfg is not None:
            self.state.upgrade_kit_installed = bool((cfg >> 25) & 1)
            sup["snapshot"] = ((cfg >> 38) & 0x3) in (1, 2)
            # Store-sent-files support: X2D-class printers carry the value at cfg
            # bit 19 but don't send the named support_save_remote_print_file_to_storage
            # bool. BS shows the row for them (verified vs BS on X2D); P1/A1 send no
            # top-level cfg and correctly hide it. The named bool below still wins
            # when a printer does report it.
            sup["save_remote_to_storage"] = True

        fun = _hx(data.get("fun"))
        if fun is not None:
            if is_printer_status_frame(data):
                self.state.upgrade_kit_supported = bool((fun >> 14) & 1)
            sup["filament_tangle"] = bool((fun >> 9) & 1)
            sup["spaghetti_detector"] = bool((fun >> 42) & 1)
            sup["pileup_detector"] = bool((fun >> 43) & 1)
            sup["nozzleclumping_detector"] = bool((fun >> 44) & 1)
            sup["airprinting_detector"] = bool((fun >> 45) & 1)
            sup["sound"] = bool((fun >> 8) & 1)
            sup["nozzle_blob"] = bool((fun >> 13) & 1)
            # BS ``is_support_door_open_check = get_flag_bits(fun, 12)``. It was
            # already being decoded into ``print_options.support_open_door`` in
            # two other places and read by nobody; stashing it HERE is what makes
            # it reachable, because this dict is the one the capability computer
            # consults and "absent" means "not reported" — a distinction
            # ``support_open_door``'s ``False`` default cannot express.
            sup["open_door_check"] = bool((fun >> 12) & 1)
            # BS ``is_support_partskip = get_flag_bits(fun, 49)``. Skipping a
            # part needs BOTH this and object labelling in the sliced plate —
            # BS checks the second as ``is_model_support_partskip``. We had only
            # the model half, and only in the UI.
            sup["partskip"] = bool((fun >> 49) & 1)
            # BS ``SetSupportCoolingFilter(get_flag_bits(fun, 46))``. Gates the
            # "Filter" sub-mode, which exists only on the cooling air-duct mode.
            sup["cooling_filter"] = bool((fun >> 46) & 1)
            # BS ``m_support_mqtt_bet_ctrl = get_flag_bits(fun, 39)`` (the typo
            # is theirs). It picks which command carries a bed setpoint:
            # ``command_set_bed`` sends ``set_bed_temp`` as JSON when this is
            # set and falls back to ``M140`` over gcode_line when it is not.
            sup["mqtt_bed_ctrl"] = bool((fun >> 39) & 1)
            # The other two halves of the same protocol split, and they sit right
            # beside it: BS ``DevAxis`` reads homing from bit 32 and axis control
            # from bit 38. Each picks a structured MQTT command over the g-code
            # BS falls back to — ``back_to_center`` and ``xyz_ctrl``.
            sup["mqtt_homing"] = bool((fun >> 32) & 1)
            sup["mqtt_axis_ctrl"] = bool((fun >> 38) & 1)
            # BS ``is_support_internal_timelapse = get_flag_bits(fun, 28)``. A
            # machine with somewhere of its own to put a timelapse — which makes
            # the SD card irrelevant to whether one can be recorded at all.
            sup["internal_timelapse"] = bool((fun >> 28) & 1)

        if isinstance(data.get("support_build_plate_marker_detect"), bool):
            sup["plate_mark"] = data["support_build_plate_marker_detect"]
        if isinstance(data.get("support_auto_recovery_step_loss"), bool):
            sup["auto_recovery"] = data["support_auto_recovery_step_loss"]
        if isinstance(data.get("support_prompt_sound"), bool):
            sup["sound"] = data["support_prompt_sound"]
        if isinstance(data.get("support_filament_tangle_detect"), bool):
            sup["filament_tangle"] = data["support_filament_tangle_detect"]
        if isinstance(data.get("support_ai_monitoring"), bool):
            sup["ai_monitoring_devcfg"] = data["support_ai_monitoring"]
        if isinstance(data.get("support_first_layer_inspect"), bool):
            sup["first_layer_inspector"] = data["support_first_layer_inspect"]
        if isinstance(data.get("support_save_remote_print_file_to_storage"), bool):
            sup["save_remote_to_storage"] = data["support_save_remote_print_file_to_storage"]
        # The two AMS Settings checkboxes BS gates on named bools rather than on
        # bits (``DeviceManager.cpp``: ``is_support_update_remain`` /
        # ``is_support_filament_backup``). The mirrored config carries the same
        # keys, but the live report is the printer's own answer and wins.
        # Which fans the machine physically has. BS ``DevFan::ParseV2_0`` reads
        # both, and they are the only honest answer: the printer publishes
        # ``big_fan1_speed`` / ``big_fan2_speed`` whether or not the fan exists,
        # so a reported speed proves nothing. Measured on an A1 Mini, which has
        # only part cooling and still echoed 100 % into all three fields.
        if isinstance(data.get("support_aux_fan"), bool):
            sup["aux_fan"] = data["support_aux_fan"]
        if isinstance(data.get("support_timelapse"), bool):
            sup["timelapse"] = data["support_timelapse"]
        if isinstance(data.get("support_chamber_fan"), bool):
            sup["chamber_fan"] = data["support_chamber_fan"]
        if isinstance(data.get("support_update_remain"), bool):
            sup["update_remain"] = data["support_update_remain"]
        if isinstance(data.get("support_filament_backup"), bool):
            sup["filament_backup"] = data["support_filament_backup"]

        fun2 = _hx(data.get("fun2"))
        if fun2 is not None:
            # BS ``is_support_update_remain_hide_display`` — a SECOND condition on
            # the remaining-capacity checkbox, ANDed with the support flag above.
            # A machine can support the feature and still be told not to show it.
            sup["update_remain_hide_display"] = bool((fun2 >> 6) & 1)
            sup["plate_align"] = bool((fun2 >> 2) & 1)
            sup["purify_air"] = bool((fun2 >> 4) & 1)
            sup["fod_check"] = bool((fun2 >> 13) & 1)
            sup["displacement_detection"] = bool((fun2 >> 14) & 1)
            sup["smart_nozzle_blob"] = bool((fun2 >> 15) & 1)
            # BS ``is_support_print_with_emmc`` (DeviceManager.cpp:4408) — may a
            # print be sent when no card is inserted.
            sup["print_with_emmc"] = bool(fun2 & 1)
            # BS ``is_support_model_internal_storage`` (DeviceManager.cpp:4413) —
            # does the file browser get an internal-storage tab. ⚠️ A DIFFERENT
            # question from the bit above: Studio gates the storage tab on this
            # one (MediaFilePanel.cpp:274) and the send on the other. A machine
            # can have one without the other; never collapse them into one flag.
            sup["model_internal_storage"] = bool((fun2 >> 17) & 1)
            # Not a print option, but ``fun2`` is decoded only here. BS
            # ``get_flag_bits_no_border(fun2, 21, 2)`` (DeviceManager.cpp).
            self.state.ams_preload_version = (fun2 >> 21) & 0b11
            # BS ``get_flag_bits_no_border(fun2, 23)``: ``cols`` / ``ctype`` set a slot's colour.
            self.state.manual_multi_color = bool((fun2 >> 23) & 1)

    def _parse_xcam_data(self, xcam_data):
        """Parse xcam data for camera settings and AI detection options."""
        if not isinstance(xcam_data, dict):
            return
        # BS parity: xcam presence gates ai_monitoring / buildplate support.
        self._apply_xcam_support(xcam_data)

        current_time = time.time()

        # Helper to check if we should accept incoming value for a module
        # OrcaSlicer pattern: simple hold timer, ignore ALL data for 3 seconds after command
        def should_accept_value(module_name: str, incoming_value: bool) -> bool:
            """Check if we should accept an incoming xcam value.

            OrcaSlicer pattern: After sending a command, ignore incoming data
            for 3 seconds. After that, accept whatever the printer sends.
            """
            if module_name not in self._xcam_hold_start:
                return True  # No hold timer, accept incoming

            hold_start = self._xcam_hold_start[module_name]
            elapsed = current_time - hold_start

            if elapsed > self._xcam_hold_time:
                # Hold timer expired - accept incoming and clear hold
                del self._xcam_hold_start[module_name]
                logger.debug("[%s] Hold expired for %s, accepting %s", self.serial_number, module_name, incoming_value)
                return True

            # Within hold period - ignore incoming data
            logger.debug(
                f"[{self.serial_number}] Ignoring {module_name}={incoming_value} "
                f"(hold active, {elapsed:.1f}s < {self._xcam_hold_time}s)"
            )
            return False

        # Log all xcam fields for debugging
        logger.debug("[%s] Parsing xcam data - all fields: %s", self.serial_number, list(xcam_data.keys()))

        # The xcam.cfg bitmask contains the ACTUAL detector states - the individual
        # boolean fields (spaghetti_detector, etc.) are often stale/cached.
        # Layout per BS DevPrintOptionsParser (each detector = [enabled, sens_low,
        # sens_high], enabled is the LOW bit; sensitivity = the two bits ABOVE it):
        # - spaghetti: enabled 7, sens 8-9
        # - pileup:    enabled 10, sens 11-12
        # - clump:     enabled 13, sens 14-15
        # - airprint:  enabled 16, sens 17-18
        # Sensitivity values: 0=low, 1=medium, 2=high
        if "cfg" in xcam_data:
            cfg = xcam_data["cfg"]
            logger.debug("[%s] xcam cfg bitmask: %s (binary: %s)", self.serial_number, cfg, bin(cfg))

            def decode_detector(enabled_bit):
                """Decode a detector from xcam.cfg (BS layout): enabled = ``enabled_bit``,
                sensitivity = the two bits above it."""
                enabled = bool((cfg >> enabled_bit) & 1)
                sens_bits = (cfg >> (enabled_bit + 1)) & 0x3
                sensitivity = {0: "low", 1: "medium", 2: "high"}.get(sens_bits, "medium")
                return enabled, sensitivity

            # Spaghetti detector (enabled 7, sens 8-9)
            cfg_spaghetti, cfg_sensitivity = decode_detector(7)
            if should_accept_value("spaghetti_detector", cfg_spaghetti):
                old_value = self.state.print_options.spaghetti_detector
                if cfg_spaghetti != old_value:
                    logger.debug(
                        f"[{self.serial_number}] spaghetti_detector changed (from cfg): {old_value} -> {cfg_spaghetti}"
                    )
                self.state.print_options.spaghetti_detector = cfg_spaghetti

            # Check hold timer for sensitivity before accepting
            if "halt_print_sensitivity" not in self._xcam_hold_start:
                if cfg_sensitivity != self.state.print_options.halt_print_sensitivity:
                    logger.debug(
                        f"[{self.serial_number}] Sensitivity changed (from cfg): "
                        f"{self.state.print_options.halt_print_sensitivity} -> {cfg_sensitivity}"
                    )
                    self.state.print_options.halt_print_sensitivity = cfg_sensitivity
            else:
                hold_start = self._xcam_hold_start["halt_print_sensitivity"]
                elapsed = current_time - hold_start
                if elapsed <= self._xcam_hold_time:
                    logger.debug(
                        f"[{self.serial_number}] Ignoring cfg sensitivity={cfg_sensitivity} "
                        f"(hold active, {elapsed:.1f}s < {self._xcam_hold_time}s)"
                    )
                else:
                    # Hold expired - accept from cfg
                    if cfg_sensitivity != self.state.print_options.halt_print_sensitivity:
                        logger.debug(
                            f"[{self.serial_number}] Sensitivity synced (from cfg after hold): "
                            f"{self.state.print_options.halt_print_sensitivity} -> {cfg_sensitivity}"
                        )
                        self.state.print_options.halt_print_sensitivity = cfg_sensitivity
                    del self._xcam_hold_start["halt_print_sensitivity"]

            # Pileup detector (bits 8-10)
            cfg_pileup, cfg_pileup_sens = decode_detector(10)
            if should_accept_value("pileup_detector", cfg_pileup):
                if cfg_pileup != self.state.print_options.pileup_detector:
                    logger.debug(
                        f"[{self.serial_number}] pileup_detector changed (from cfg): {self.state.print_options.pileup_detector} -> {cfg_pileup}"
                    )
                    self.state.print_options.pileup_detector = cfg_pileup
            # Pileup sensitivity with hold timer
            if "pileup_sensitivity" not in self._xcam_hold_start:
                if cfg_pileup_sens != self.state.print_options.pileup_sensitivity:
                    logger.debug(
                        f"[{self.serial_number}] pileup_sensitivity changed (from cfg): {self.state.print_options.pileup_sensitivity} -> {cfg_pileup_sens}"
                    )
                    self.state.print_options.pileup_sensitivity = cfg_pileup_sens
            else:
                hold_start = self._xcam_hold_start["pileup_sensitivity"]
                elapsed = current_time - hold_start
                if elapsed > self._xcam_hold_time:
                    if cfg_pileup_sens != self.state.print_options.pileup_sensitivity:
                        logger.debug(
                            f"[{self.serial_number}] pileup_sensitivity synced (from cfg after hold): {self.state.print_options.pileup_sensitivity} -> {cfg_pileup_sens}"
                        )
                        self.state.print_options.pileup_sensitivity = cfg_pileup_sens
                    del self._xcam_hold_start["pileup_sensitivity"]

            # Clump/nozzle clumping detector (bits 11-13)
            cfg_clump, cfg_clump_sens = decode_detector(13)
            if should_accept_value("clump_detector", cfg_clump):
                if cfg_clump != self.state.print_options.nozzle_clumping_detector:
                    logger.debug(
                        f"[{self.serial_number}] nozzle_clumping_detector changed (from cfg): {self.state.print_options.nozzle_clumping_detector} -> {cfg_clump}"
                    )
                    self.state.print_options.nozzle_clumping_detector = cfg_clump
            # Clump sensitivity with hold timer
            if "nozzle_clumping_sensitivity" not in self._xcam_hold_start:
                if cfg_clump_sens != self.state.print_options.nozzle_clumping_sensitivity:
                    logger.debug(
                        f"[{self.serial_number}] nozzle_clumping_sensitivity changed (from cfg): {self.state.print_options.nozzle_clumping_sensitivity} -> {cfg_clump_sens}"
                    )
                    self.state.print_options.nozzle_clumping_sensitivity = cfg_clump_sens
            else:
                hold_start = self._xcam_hold_start["nozzle_clumping_sensitivity"]
                elapsed = current_time - hold_start
                if elapsed > self._xcam_hold_time:
                    if cfg_clump_sens != self.state.print_options.nozzle_clumping_sensitivity:
                        logger.debug(
                            f"[{self.serial_number}] nozzle_clumping_sensitivity synced (from cfg after hold): {self.state.print_options.nozzle_clumping_sensitivity} -> {cfg_clump_sens}"
                        )
                        self.state.print_options.nozzle_clumping_sensitivity = cfg_clump_sens
                    del self._xcam_hold_start["nozzle_clumping_sensitivity"]

            # Airprint detector (bits 14-16)
            cfg_airprint, cfg_airprint_sens = decode_detector(16)
            if should_accept_value("airprint_detector", cfg_airprint):
                if cfg_airprint != self.state.print_options.airprint_detector:
                    logger.debug(
                        f"[{self.serial_number}] airprint_detector changed (from cfg): {self.state.print_options.airprint_detector} -> {cfg_airprint}"
                    )
                    self.state.print_options.airprint_detector = cfg_airprint
            # Airprint sensitivity with hold timer
            if "airprint_sensitivity" not in self._xcam_hold_start:
                if cfg_airprint_sens != self.state.print_options.airprint_sensitivity:
                    logger.debug(
                        f"[{self.serial_number}] airprint_sensitivity changed (from cfg): {self.state.print_options.airprint_sensitivity} -> {cfg_airprint_sens}"
                    )
                    self.state.print_options.airprint_sensitivity = cfg_airprint_sens
            else:
                hold_start = self._xcam_hold_start["airprint_sensitivity"]
                elapsed = current_time - hold_start
                if elapsed > self._xcam_hold_time:
                    if cfg_airprint_sens != self.state.print_options.airprint_sensitivity:
                        logger.debug(
                            f"[{self.serial_number}] airprint_sensitivity synced (from cfg after hold): {self.state.print_options.airprint_sensitivity} -> {cfg_airprint_sens}"
                        )
                        self.state.print_options.airprint_sensitivity = cfg_airprint_sens
                    del self._xcam_hold_start["airprint_sensitivity"]

            # FOD check (xcam.cfg bit 21) + displacement (bit 22) + buildplate
            # align (bit 20) — value only, no sensitivity (BS DevPrintOptions.cpp
            # :77-84).
            cfg_fod = bool((cfg >> 21) & 0x1)
            if should_accept_value("fod_check", cfg_fod):
                self.state.print_options.fod_check = cfg_fod
            cfg_disp = bool((cfg >> 22) & 0x1)
            if should_accept_value("displacement_detection", cfg_disp):
                self.state.print_options.displacement_detection = cfg_disp
            cfg_align = bool((cfg >> 20) & 0x1)
            if should_accept_value("plate_offset_switch", cfg_align):
                self.state.print_options.plate_align_check = cfg_align

        # Camera settings
        if "ipcam_record" in xcam_data:
            self.state.ipcam = xcam_data.get("ipcam_record") == "enable"
        if "timelapse" in xcam_data:
            self.state.timelapse = xcam_data.get("timelapse") == "enable"
            # Track if timelapse was ever active during this print
            if self.state.timelapse and self._was_running:
                self._timelapse_during_print = True

        # Skip spaghetti_detector boolean field - we read from cfg bitmask above
        if "print_halt" in xcam_data:
            self.state.print_options.print_halt = bool(xcam_data.get("print_halt"))
        # Skip halt_print_sensitivity field - it's always stale ("medium").
        # We read the actual spaghetti sensitivity from xcam.cfg bits 8-9 above.
        if "first_layer_inspector" in xcam_data:
            new_value = bool(xcam_data.get("first_layer_inspector"))
            if should_accept_value("first_layer_inspector", new_value):
                self.state.print_options.first_layer_inspector = new_value
        if "printing_monitor" in xcam_data:
            new_value = bool(xcam_data.get("printing_monitor"))
            if should_accept_value("printing_monitor", new_value):
                self.state.print_options.printing_monitor = new_value
        if "buildplate_marker_detector" in xcam_data:
            new_value = bool(xcam_data.get("buildplate_marker_detector"))
            if should_accept_value("buildplate_marker_detector", new_value):
                self.state.print_options.buildplate_marker_detector = new_value
                # BS reads BOTH buildplate mark and type values from this same
                # nested field (DevPrintOptions.cpp:112/120).
                self.state.print_options.plate_type_detect = new_value
        if "allow_skip_parts" in xcam_data:
            new_value = bool(xcam_data.get("allow_skip_parts"))
            if should_accept_value("allow_skip_parts", new_value):
                self.state.print_options.allow_skip_parts = new_value

        # Additional AI detectors - these are decoded from cfg bitmask above, not from
        # individual boolean fields (which are not sent by the printer)
        # pileup_detector, nozzle_clumping_detector, airprint_detector - from cfg
        # auto_recovery_step_loss and filament_tangle_detect - tracked locally only
        if "auto_recovery_step_loss" in xcam_data:
            self.state.print_options.auto_recovery_step_loss = bool(xcam_data.get("auto_recovery_step_loss"))
        if "filament_tangle_detect" in xcam_data:
            self.state.print_options.filament_tangle_detect = bool(xcam_data.get("filament_tangle_detect"))

    @staticmethod
    def _resolve_local_slot_from_mapping(
        local_slot: int, mapping_raw: list | None, units: set[int] | None = None
    ) -> int | None:
        """Resolve a local AMS slot ID to a global tray ID using the MQTT mapping field.

        The MQTT mapping field is an array of snow-encoded values:
        each entry = ams_hw_id * 256 + slot_id (65535 = unmapped).

        Finds entries where the local slot matches, then computes the global tray ID.
        Returns the global ID if exactly one AMS matches, or None if ambiguous/unavailable.
        ``units`` narrows the candidates to those AMS units (the ones on the active nozzle).
        """
        if not isinstance(mapping_raw, list) or not mapping_raw:
            return None

        candidates: set[int] = set()
        for value in mapping_raw:
            if not isinstance(value, int) or isinstance(value, bool):
                continue
            split = split_wire_slot(value)
            if split is None:
                continue
            ams_hw_id, slot = split
            if units is not None and ams_hw_id not in units:
                continue
            if 0 <= ams_hw_id <= 3 and wire_local_slot(slot) == local_slot:
                candidates.add(global_tray_id(ams_hw_id, local_slot))
            elif is_ams_ht_id(ams_hw_id) and local_slot == 0:
                candidates.add(ams_hw_id)

        if len(candidates) == 1:
            return candidates.pop()
        return None

    def _store_active_extruder(self, state_val: object) -> None:
        """The printing nozzle out of ``device.extruder.state`` (bits 4-7); anything unreadable is skipped."""
        if isinstance(state_val, bool) or not isinstance(state_val, int):
            return
        # ``device.extruder.state`` is a packed bitfield. BS
        # ``DevExtruderSystem.cpp`` reads it as:
        #
        #   bits  0..3  total extruder count
        #   bits  4..7  CURRENT extruder id      <- the one printing now
        #   bits  8..11 TARGET extruder id       <- the one being switched to
        #   bits 12..14 switch state
        #   bits 15..18 currently-loading extruder id
        #   bit  19     busy loading
        #
        # We read ``(state_val >> 8) & 0x1`` — the low bit of the
        # **target** field. While a tool change is in flight target and
        # current disagree, so the spool written to the archive (and
        # pushed to Spoolman) was the one being switched TO, not the one
        # that laid the plastic. On a two-extruder machine the values
        # coincide the rest of the time, which is why it looked fine.
        new_extruder = (state_val >> 4) & 0xF
        if new_extruder != self.state.active_extruder:
            logger.debug(
                f"[{self.serial_number}] ACTIVE EXTRUDER CHANGED (state bits 4-7): "
                f"{self.state.active_extruder} -> {new_extruder} (0=right, 1=left) "
                f"[state={state_val}, target={(state_val >> 8) & 0xF}]"
            )
            self.state.active_extruder = new_extruder

    def _store_extruder_snow(self, extruder_info: object) -> frozenset[int]:
        """Each nozzle's ``snow`` (slot now) as a global tray id; returns the nozzles it stored.

        snow encodes AMS ID in high byte: ams_id = snow >> 8, slot = snow & 0xFF. An entry that is not
        readable is skipped: it must not cost the frame the fields that follow it.
        """
        stored: set[int] = set()
        if not isinstance(extruder_info, list):
            return frozenset()
        for ext_info in extruder_info:
            if not isinstance(ext_info, dict):
                continue
            ext_id = ext_info.get("id")
            snow = ext_info.get("snow")
            if isinstance(ext_id, bool) or not isinstance(ext_id, int) or ext_id > 1:
                continue
            if isinstance(snow, bool) or not isinstance(snow, int):
                continue
            # Normalize H2D snow value to global tray ID (0xFFFF is (255, 255) "unloaded")
            parts = wire_parts(snow)
            if parts is None:
                continue
            ams_id, slot = parts
            if 0 <= ams_id <= 3:
                # Regular AMS slot
                global_tray = global_tray_id(ams_id, wire_local_slot(slot))
                old_val = self.state.h2d_extruder_snow.get(ext_id)
                if old_val != global_tray:
                    logger.debug(
                        f"[{self.serial_number}] H2D extruder[{ext_id}] snow: "
                        f"raw={snow} (AMS {ams_id} slot {slot}) -> global tray {global_tray}"
                    )
                self.state.h2d_extruder_snow[ext_id] = global_tray
            elif ams_id == 254 or ams_id == 255:
                # External spool or unloaded
                normalized = 254 if slot != 255 else 255
                old_val = self.state.h2d_extruder_snow.get(ext_id)
                if old_val != normalized:
                    logger.debug(
                        f"[{self.serial_number}] H2D extruder[{ext_id}] snow: "
                        f"raw={snow} -> {'external' if normalized == 254 else 'unloaded'}"
                    )
                self.state.h2d_extruder_snow[ext_id] = normalized
            elif is_ams_ht_id(ams_id):
                # External spool with hub mapping
                old_val = self.state.h2d_extruder_snow.get(ext_id)
                if old_val != ams_id:
                    logger.debug(
                        f"[{self.serial_number}] H2D extruder[{ext_id}] snow: raw={snow} -> external hub {ams_id}"
                    )
                self.state.h2d_extruder_snow[ext_id] = ams_id
            else:
                continue  # the firmware's initial sentinel and anything else: says nothing
            stored.add(ext_id)
        return frozenset(stored)

    def _parse_extruder_position(self, print_data: dict) -> None:
        """Read THIS frame's nozzle data before its AMS block (upstream e3824097f).

        A dual-nozzle printer's ``ams.tray_now`` is a bare slot; the active nozzle and that nozzle's
        ``snow`` say which unit it belongs to. Read after the AMS block, a frame that carried the new slot
        together with the new snow was resolved against the snow of the frame before -- the old tray --
        and nothing recomputed it until the next ``tray_now`` report. ``_update_state`` reads the same
        values again through the same two helpers; that second read changes nothing.
        """
        device = print_data.get("device")
        extruder = device.get("extruder") if isinstance(device, dict) else None
        if not isinstance(extruder, dict):
            return
        self._store_active_extruder(extruder.get("state"))
        info = extruder.get("info")
        if self.direct_rack:
            # One toolhead: its ``snow`` names the tray now, as Studio reads it.
            self._snow_in_frame = self._store_direct_rack_snow(info, print_data)
            self._store_filament_change(extruder, print_data.get("ams"))
            return
        # ``has_h2d_extruder_info`` in ``_update_state``: two nozzles or it is not this data.
        if isinstance(info, list) and len(info) >= 2:
            self._snow_in_frame = self._store_extruder_snow(info)

    def _apply_toolhead_temp(self, entry: object, temps: dict) -> None:
        """A direct rack's toolhead temperature: ``temp`` bits 0-15 current, 16-31 target (Studio ``ParseV2_0``).

        The hotend on the toolhead is the one heating; a target we set locally
        in the last five seconds is not overwritten, as on the other nozzles.
        """
        if not isinstance(entry, dict) or "temp" not in entry:
            return
        raw = as_int(entry.get("temp"))
        if raw is None or raw < 0:
            return
        current = raw & 0xFFFF
        target = (raw >> 16) & 0xFFFF
        respect_local_target = (time.time() - self.state.temperatures.get("_nozzle_target_set_time", 0)) < 5.0
        if -50 < current < 500:
            temps["nozzle"] = float(current)
        if 0 <= target < 500 and not respect_local_target:
            temps["nozzle_target"] = float(target)
        effective_target = self.state.temperatures.get("nozzle_target", 0) if respect_local_target else target
        temps["nozzle_heating"] = bool(effective_target) and current < effective_target

    def _store_direct_rack_snow(self, extruder_info: object, print_data: dict) -> frozenset[int]:
        """A direct rack's tray now from ``device.extruder.info[0].snow`` = ``(ams_id << 8) | slot``.

        Studio's source for the tray of a direct-connected rack (it never reads
        ``ams.tray_now`` there). A low byte 0xFF is "nothing loaded"; a value
        that names no slot of this printer says nothing and is not stored.
        Returns ``{0}`` when this frame carried a usable snow.
        """
        if not isinstance(extruder_info, list):
            return frozenset()
        entry = next(
            (e for e in extruder_info if isinstance(e, dict) and as_int(e.get("id")) in (0, None)),
            None,
        )
        if entry is None or "snow" not in entry:
            return frozenset()
        split = wire_parts(entry.get("snow"))
        if split is None:
            return frozenset()
        if split[1] == 0xFF:
            tray = 255
        else:
            tray = self.tray_layout().decode_wire_slot(entry.get("snow"))
            if tray is None:
                return frozenset()
        if tray != self.state.tray_now:
            logger.debug("[%s] direct rack snow=%s -> tray %s", self.serial_number, entry.get("snow"), tray)
        self.state.tray_now = tray
        self._direct_rack_snow_tray = tray
        # 255 from a real slot (0xFF00) is PrintTool 1's input; from a low byte 0xFF it is
        # nothing. Only this parse decides it — a bare ``tray_now`` 255 is both.
        self.state.direct_rack_input_loaded = split[1] != 0xFF and tray == EXTERNAL_MAIN_ID
        ams_block = print_data.get("ams")
        if not (isinstance(ams_block, dict) and "tray_now" in ams_block) and self._is_journal_tray(tray):
            # No ``ams.tray_now`` in this frame to journal the change through.
            self._observe_journal_tray(tray, _packet_layer(print_data))
        return frozenset({0})

    def _store_filament_change(self, extruder: dict, ams_block: object) -> None:
        """A direct rack's running filament change, as Studio reads it (``utils/direct_rack.FilamentChange``).

        ``device.extruder.state`` bit 19 = a change is running, bits 15-18 its
        extruder (``DevExtderSystem`` ``ParseV2_0``; Studio believes it only with
        the new protocol); that extruder's ``info[].stat`` bits 0-7 = its step.
        ``ams.csl`` (or ``ams.cs``) = the trays it changes; ``ams.stat`` bits
        0-3 = the AMS task status, 1 abnormal (``DevFilaSystem``).
        """
        state_value = as_int(extruder.get("state"))
        if state_value is not None:
            self.state.filament_change_busy = bool((state_value >> 19) & 1)
            loading = (state_value >> 15) & 0xF
            info = extruder.get("info")
            if isinstance(info, list):
                entry = next(
                    (e for e in info if isinstance(e, dict) and as_int(e.get("id")) in (loading, None)),
                    None,
                )
                stat = as_int(entry.get("stat")) if isinstance(entry, dict) else None
                if stat is not None:
                    step = stat & 0xFF
                    self.state.filament_change_step = step if step else None
        if not isinstance(ams_block, dict):
            return
        key = "csl" if "csl" in ams_block else ("cs" if "cs" in ams_block else None)
        if key is not None and isinstance(ams_block.get(key), list):
            layout = self.tray_layout()
            trays: list[int] = []
            for encoded in ams_block[key]:
                tray = layout.decode_wire_slot(encoded)
                if tray is not None:
                    trays.append(tray)
            self.state.filament_change_slots = trays
        if "stat" in ams_block and (ams_stat := as_int(ams_block.get("stat"))) is not None:
            self.state.ams_task_abnormal = (ams_stat & 0xF) == 1

    def filament_change(self):
        """This printer's running filament change (``utils/direct_rack.FilamentChange``) — a direct rack only."""
        from backend.app.utils.direct_rack import FilamentChange

        if not self.direct_rack:
            return FilamentChange()
        active = self.state.filament_change_busy and self.state.enable_np
        return FilamentChange(
            active=active,
            slots=frozenset(self.state.filament_change_slots) if active else frozenset(),
            abnormal=active and self.state.ams_task_abnormal,
            step=self.state.filament_change_step if active else None,
        )

    def _store_rack_holder_facts(self, device: dict) -> None:
        """A direct rack's ``holder.stat`` / ``holder.info2`` and the ``device.nozzle`` masks ``exist`` / ``hc``.

        Studio (``DevNozzleRack::ParseRackInfoV1_0``, ``DevNozzleSystemParser::ParseV2_0``)
        reads these for the rack's readiness and each hotend's presence. Each is
        sticky: a frame without it leaves the last value alone.
        """
        holder = device.get("holder")
        if isinstance(holder, dict):
            if "stat" in holder and (stat := as_int(holder.get("stat"))) is not None:
                self.state.rack_holder_status = stat
            if "info2" in holder and (info2 := as_int(holder.get("info2"))) is not None:
                self.state.rack_holder_info2 = info2
            if "job" in holder and (job := as_int(holder.get("job"))) is not None:
                self.state.rack_holder_job = job
        ht = device.get("ht")
        if isinstance(ht, dict):
            self.state.ht_dryer = {**(self.state.ht_dryer or {}), **ht}
            if as_int(ht.get("remain_time")) is not None:
                self._ht_dry_time_fresh = True
        nozzle = device.get("nozzle")
        if isinstance(nozzle, dict):
            if "state" in nozzle and (nozzle_state := as_int(nozzle.get("state"))) is not None:
                self.state.rack_reading_flag = (nozzle_state >> 13) & 0xFF
            if "exist" in nozzle and (exist := as_int(nozzle.get("exist"))) is not None:
                self.state.nozzle_exist_mask = exist
            if "hc" in nozzle and (hc := as_int(nozzle.get("hc"))) is not None:
                self.state.nozzle_hc_mask = hc

    def rack_state(self) -> RackState:
        """This printer's direct rack — its hotends and holder (``utils/direct_rack``); ``NO_RACK`` elsewhere."""
        layout = self.tray_layout()
        if not layout.direct_rack:
            return NO_RACK
        return build_rack_state(
            self.state.nozzle_rack,
            layout,
            exist_mask=self.state.nozzle_exist_mask,
            hc_mask=self.state.nozzle_hc_mask,
            holder_status=self.state.rack_holder_status,
            holder_info2=self.state.rack_holder_info2,
            rack_type=self.state.direct_rack_type,
            units=[uid for uid, _ in layout.units],
            reading_flag=self.state.rack_reading_flag,
            holder_job=self.state.rack_holder_job,
            job_src=self.state.nozzle_rack_src_id,
            job_tar=self.state.nozzle_rack_tar_id,
        )

    def _normalize_a2l_am_units(self, ams_list) -> None:
        """A2L AMS-Lite normalisation: rewrite the physical unit id 16 → 6 in
        place, as early as possible, so every downstream reader — the merge,
        ``apply_tray_exist_bits`` (bit base 24), the API, usage tracking, the DB
        constraint — sees the normalised id and needs no special-casing.
        ``tray_now`` (local) and the outbound wire are handled separately. Only
        id 16 is ever touched, so every other printer/AMS type is unaffected.
        Runs on both the dict-wrapped and bare-list AMS shapes.
        """
        if not isinstance(ams_list, list):
            return
        for unit in ams_list:
            if not isinstance(unit, dict):
                continue
            try:
                uid = int(unit.get("id"))
            except (TypeError, ValueError):
                continue
            if uid == A2L_LITE_PHYSICAL_AMS_ID:
                unit["id"] = A2L_LITE_NORMALIZED_AMS_ID
                if not self._has_a2l_am_unit:
                    logger.info(
                        "[%s] A2L AMS-Lite detected (unit id 16) — normalising to id %d",
                        self.serial_number,
                        A2L_LITE_NORMALIZED_AMS_ID,
                    )
                self._has_a2l_am_unit = True

    def _maybe_trigger_external_spool_change(self):
        """Fire ``on_ams_change`` when the external spool's identity changes.

        The AMS change-hash in ``_handle_ams_data`` is built only from AMS units,
        so an external-spool-only filament swap would otherwise never re-run the
        inventory reconciliation that unlinks a stale ``ams_id=255`` assignment
        (the branch in ``main.on_ams_change``). The reconciliation reads
        ``vt_tray`` from live status itself, so we only need to re-fire the
        callback with the current merged AMS data (#2575).

        Reads ``raw_data["vt_tray"]``, which by this point holds either the real
        ``vt_tray`` or the H2-series ``vir_slot`` list (``_process_message`` folds
        the latter into the same key, single-slot ``id`` 255->254 remap applied).

        BamDude divergence — the first observation SEEDS the hash without firing.
        Upstream fires on the None -> first-value transition, but on our tree the
        connect-time pushall carries both ``print.ams`` and ``vt_tray`` in ONE
        message, and ``_previous_ams_hash`` also starts at None: upstream's shape
        therefore dispatches ``on_ams_change`` twice, concurrently, on every
        printer on every (re)connect. That handler holds a DB session across
        Spoolman HTTP I/O, so a guaranteed double-run is a real cost. The AMS path
        already covers connect-time reconciliation; this detector only has to
        catch *subsequent* swaps, which is exactly what the bug is about.
        """
        import hashlib

        vt_tray = self.state.raw_data.get("vt_tray")
        if not isinstance(vt_tray, list):
            return
        # Identity fields only — deliberately exclude `remain` so a print's
        # steadily-dropping fill percentage doesn't fire on every MQTT push.
        fp_parts = [
            f"{vt.get('id')}:{vt.get('tray_type')}:{vt.get('tray_color')}:"
            f"{vt.get('tag_uid')}:{vt.get('tray_uuid')}:{vt.get('tray_info_idx')}"
            for vt in vt_tray
            if isinstance(vt, dict)
        ]
        vt_hash = hashlib.md5(":".join(fp_parts).encode(), usedforsecurity=False).hexdigest()
        if vt_hash == self._previous_vt_tray_hash:
            return
        seeding = self._previous_vt_tray_hash is None
        self._previous_vt_tray_hash = vt_hash
        if seeding or not self.on_ams_change:
            return
        logger.debug("[%s] External spool identity changed, triggering sync callback", self.serial_number)
        self.on_ams_change(self.state.raw_data.get("ams") or [])

    def _units_carrying_dry_time(self, reported: object, merged_ams: list) -> set[int]:
        """The AMS ids whose countdown the printer reported itself since it was last read.

        The merged state keeps a unit's last countdown through a frame that does
        not name it, so only these say what the printer just reported. A regular
        unit's is its own entry's ``dry_time``. A rack AMS's countdown is its
        dryer's, lifted onto the unit (``direct_rack.lift_rack_drying``), so the
        lifted value is no report: an AMS 3H's counts when its own entry's
        drying zone named ``dry_time``, an AMS 3P's when the P3C's ``device.ht``
        named ``remain_time`` (``_ht_dry_time_fresh``) - that module is kept
        between frames.
        """
        own: dict[int, dict] = {}
        for entry in reported if isinstance(reported, list) else []:
            if isinstance(entry, dict) and (entry_id := as_int(entry.get("id"))) is not None:
                own[entry_id] = entry
        ht_countdown = as_int((self.state.ht_dryer or {}).get("remain_time")) is not None
        carried: set[int] = set()
        for unit in merged_ams:
            ams_id = as_int(unit.get("id")) if isinstance(unit, dict) else None
            if ams_id is None:
                continue
            typed = unit_type(unit)
            entry = own.get(ams_id)
            if typed is not None and typed[1] == AmsType.ZMULTI_A and entry is not None:
                found = dryable_zone(entry)
                if found is not None and as_int(found[2].get("dry_time")) is not None:
                    carried.add(ams_id)
                    continue
            if typed is not None and typed[1] == AmsType.ZMULTI_B and unit.get("ht_dryer") and ht_countdown:
                if self._ht_dry_time_fresh:
                    carried.add(ams_id)
                continue
            if entry is not None and entry.get("dry_time") is not None:
                carried.add(ams_id)
        return carried

    def _note_drying_out_of_sight(self, *, power_cut: bool = False, disconnected: bool = False) -> None:
        """Remember which AMS units were drying when the printer went out of sight (upstream #3662).

        Called when the MQTT connection drops or goes stale, and when BamDude
        presumes the power gone because it switched the printer's plug off
        (``note_power_off``). The first of these in a gap wins: it holds the
        last report before it. A P3C module's report not yet read by an AMS
        block is from before the gap, so it can never answer for it.
        """
        self._ht_dry_time_fresh = False
        now = time.monotonic()
        for ams_id, remaining in self._previous_dry_times.items():
            if remaining > 0 and ams_id not in self._dry_unseen:
                self._dry_unseen[ams_id] = (remaining, self._dry_seen_at.get(ams_id, now))
        if power_cut and self._dry_unseen:
            self._dry_power_cut = True
        if disconnected and self._dry_power_cut:
            self._dry_power_cut_disconnected = True

    def note_power_off(self) -> None:
        """BamDude switched the printer's plug off: a drying cycle under it is cut, not finished (#3662)."""
        self._note_drying_out_of_sight(power_cut=True)

    # How long after BamDude switched the printer's plug off a message may
    # still be one the printer sent before the power went: a relay that opens
    # after ``turn_off`` returned (an MQTT plug with no state topic), the
    # printer's PSU holding it up for a moment, a frame already in the socket.
    POWER_CUT_GRACE_SECONDS = 15.0

    def note_power_cut_by_bamdude(self) -> None:
        """BamDude switched the printer's mains plug off: out of sight from now on because the power went."""
        # The time first: a message on paho's thread between the two lines
        # then finds the grace already running, never an old stamp.
        self._power_cut_marked_at = time.monotonic()
        self.power_cut_by_bamdude = True

    def _heard_after_power_cut(self) -> None:
        """The printer answered: the power cut is over, unless the answer may have left it before the power went."""
        if self.power_cut_by_bamdude and time.monotonic() - self._power_cut_marked_at > self.POWER_CUT_GRACE_SECONDS:
            self.power_cut_by_bamdude = False

    def _dry_end_was_cut_off(self, ams_id: int, previous: int, current: int) -> bool:
        """Did this unit's cycle end while the printer was out of sight, short of its time (upstream #3662)?

        Asked on every frame whose own entry for the unit carries ``dry_time``;
        only the first one after a gap for a unit that was drying then can
        answer True. That report reading 0 is a cut-off cycle when its countdown
        could not have run out in the gap, or when BamDude switched the plug off
        under it and the connection then dropped. Otherwise the cycle may have
        finished while unseen (a network drop near its end) and counts as finished.

        A running countdown heard within the grace after BamDude switched the
        plug off (``power_cut_by_bamdude`` still up) may have left the printer
        before the power went: it closes nothing, so the gap the cut opened,
        and that it was a cut, stand until the printer is heard after it.
        """
        now = time.monotonic()
        self._dry_seen_at[ams_id] = now
        if self.power_cut_by_bamdude and current != 0 and ams_id in self._dry_unseen:
            return False
        unseen = self._dry_unseen.pop(ams_id, None)
        power_cut = self._dry_power_cut and self._dry_power_cut_disconnected
        if not self._dry_unseen:
            self._dry_power_cut = False
            self._dry_power_cut_disconnected = False
        if unseen is None or current != 0 or previous <= 0:
            return False
        remaining, seen_at = unseen
        minutes_unseen = (now - seen_at) / 60
        return power_cut or remaining - minutes_unseen > _UNSEEN_DRY_END_SLACK_MINUTES

    def _observe_dry_countdowns(self, merged_ams: list, carried: set[int]) -> None:
        """Stamp ``dry_countdown_stalled`` on each unit of a status frame.

        A printer can take a drying command, keep its countdown and not heat
        (upstream #2896 / #3096). A live countdown ticks once a minute, so a
        ``dry_time`` above zero that has not CHANGED for longer than
        ``DRY_COUNTDOWN_STALL_SECONDS``, in no live phase, is such a timer -
        read through ``utils/ams_drying.is_countdown_parked``.

        Only a unit whose countdown the printer just reported (``carried``, from
        ``_units_carrying_dry_time``) is judged: the merged value of a tray-only
        partial is what we remembered, not what the printer just said, and may
        neither raise the flag nor restart the wait. A live phase clears it on
        any frame.
        """
        now = time.monotonic()
        for unit in merged_ams:
            try:
                ams_id = int(unit.get("id", -1))
            except (TypeError, ValueError):
                continue
            if unit.get("dry_status") in _ACTIVE_DRY_STATUSES:
                unit["dry_countdown_stalled"] = False
            if ams_id not in carried:
                continue
            try:
                current = int(unit.get("dry_time"))
            except (TypeError, ValueError):
                continue
            seen = self._dry_countdown_seen.get(ams_id)
            if seen is None or seen[0] != current:
                seen = (current, now)
                self._dry_countdown_seen[ams_id] = seen
            unit["dry_countdown_stalled"] = bool(
                current > 0
                and unit.get("dry_status") not in _ACTIVE_DRY_STATUSES
                and now - seen[1] > DRY_COUNTDOWN_STALL_SECONDS
            )

    def _restart_dry_countdown_watch(self, ams_id: int) -> None:
        """A drying command went out for this unit: what was parked is being replaced.

        A start over a parked timer of the same length leaves the value as it
        was, so without this the new cycle would read parked from its first report.
        """
        self._dry_countdown_seen.pop(ams_id, None)
        for unit in self.state.raw_data.get("ams") or []:
            if isinstance(unit, dict) and str(unit.get("id")) == str(ams_id):
                unit["dry_countdown_stalled"] = False

    def _handle_ams_data(self, ams_data, *, presence_is_status=True, printer_status=None):
        """Handle AMS data changes for Spoolman integration.

        This is called when we receive top-level AMS data in MQTT messages.
        It detects changes and triggers the callback for Spoolman sync.
        """
        import hashlib

        # Handle nested ams structure: {"ams": {"ams": [...]}} or {"ams": [...]}
        # Also handle P1S partial updates: {"tray_now": ..., "tray_tar": ...} without "ams" key
        ams_list = None
        if isinstance(ams_data, dict):
            if "ams" in ams_data:
                ams_list = ams_data["ams"]
                self._normalize_a2l_am_units(ams_list)
            # Log all AMS dict fields to debug tray_now for H2D dual-nozzle
            non_list_fields = {k: v for k, v in ams_data.items() if k != "ams"}
            if non_list_fields:
                logger.debug("[%s] AMS dict fields: %s", self.serial_number, non_list_fields)

            # AMS system-level user settings (BS "AMS Settings" dialog).
            # Each respects a 3-second hold-timer so a just-sent toggle isn't
            # clobbered by the printer's interleaved echo (BS HOLD_TIME_3SEC).
            _ams_settings_now = time.time()
            _ams_hold_ttl = 3.0

            def _ams_hold_active(flag_name: str) -> bool:
                ts = self.state.ams_settings_hold.get(flag_name)
                return ts is not None and (_ams_settings_now - ts) < _ams_hold_ttl

            if "insert_flag" in ams_data and not _ams_hold_active("ams_insertion_update"):
                self.state.ams_insertion_update = bool(ams_data["insert_flag"])
            if "power_on_flag" in ams_data and not _ams_hold_active("ams_power_on_update"):
                self.state.ams_power_on_update = bool(ams_data["power_on_flag"])
            if "calibrate_remain_flag" in ams_data and not _ams_hold_active("ams_remain_capacity"):
                self.state.ams_remain_capacity = bool(ams_data["calibrate_remain_flag"])

            # IMPORTANT: Parse ams_status FIRST before tray_now, so we have fresh status
            # when checking if we're in filament change mode for tray_now disambiguation
            if "ams_status" in ams_data:
                raw_ams_status = ams_data["ams_status"]
                if isinstance(raw_ams_status, str):
                    try:
                        self.state.ams_status = int(raw_ams_status)
                    except ValueError:
                        self.state.ams_status = 0
                else:
                    self.state.ams_status = raw_ams_status if raw_ams_status is not None else 0
                # Compute main and sub status
                self.state.ams_status_sub = self.state.ams_status & 0xFF
                self.state.ams_status_main = (self.state.ams_status >> 8) & 0xFF
                logger.debug(
                    f"[{self.serial_number}] ams_status: {self.state.ams_status} "
                    f"(main={self.state.ams_status_main}, sub={self.state.ams_status_sub})"
                )

            # Parse tray_tar / tray_pre (RAW). These identify the slot the firmware
            # now expects (tray_tar) and the slot loaded before (tray_pre) — the key
            # signal for a runout PAUSE where AMS Filament Backup has advanced to the
            # next compatible slot (upstream #2587). Stored raw here; globalised at
            # the API boundary because that resolution needs the AMS layout. On
            # H2D/multi-AMS these are local slot numbers (0-3), not global IDs.
            for _tray_key in ("tray_tar", "tray_pre"):
                if _tray_key in ams_data:
                    _raw = ams_data[_tray_key]
                    if isinstance(_raw, str):
                        try:
                            _val = int(_raw)
                        except ValueError:
                            _val = 255
                    else:
                        _val = _raw if _raw is not None else 255
                    if self.direct_rack:
                        _val = self._direct_rack_runout_tray(_val, getattr(self.state, _tray_key))
                    _prev = getattr(self.state, _tray_key)
                    setattr(self.state, _tray_key, _val)
                    # Log changes only while paused — the moment the operator cares —
                    # so a healthy print's normal tar churn doesn't spam the log.
                    if _val != _prev and _val not in (255, -1) and self.state.state == "PAUSE":
                        logger.info(
                            "[%s] AMS %s changed to %s while paused (expected/previous slot signal)",
                            self.serial_number,
                            _tray_key,
                            _val,
                        )

            # Parse tray_now from AMS dict - this is the currently loaded tray global ID
            # Note: tray_tar is also available but on H2D it's just slot number (0-3), not global ID
            if "tray_now" in ams_data:
                raw_tray_now = ams_data["tray_now"]
                # Convert string to int if needed
                if isinstance(raw_tray_now, str):
                    try:
                        parsed_tray_now = int(raw_tray_now)
                    except ValueError:
                        parsed_tray_now = 255
                else:
                    parsed_tray_now = raw_tray_now if raw_tray_now is not None else 255
                self._reported_tray_now = parsed_tray_now

                # H2D dual-nozzle printers report only slot number (0-3), not global tray ID
                # Use active_extruder + ams_extruder_map to determine which AMS the slot belongs to
                # Single-nozzle printers with multiple AMS (e.g. P2S) also report local slot IDs (#420)
                # - disambiguated below using MQTT mapping field
                ams_map = self.state.ams_extruder_map
                # Set when nothing says which unit a bare slot belongs to: such a report names no tray,
                # and is kept out of the print's journal below (upstream 3ddd324f8, owner's P19).
                unresolved = False
                if self.direct_rack:
                    # A direct rack (H3C, P3C): the frame's own ``snow`` already set
                    # the tray (``_parse_extruder_position``, Studio's source); a frame
                    # without it carries the rack's bare slot (upstream's capture).
                    if not self._snow_in_frame:
                        # An AMS on a rack input reports the same bare slot as the rack:
                        # the toolhead's last snow names its unit (upstream #3906).
                        fed_tray = self._direct_rack_fed_ams_tray(parsed_tray_now)
                        self.state.tray_now = (
                            fed_tray
                            if fed_tray is not None
                            else self._direct_rack_tray(parsed_tray_now, self.state.tray_now)
                        )
                        # A bare 255 says nothing about PrintTool 1's input; another
                        # tray now does: the input is no longer what is loaded.
                        if self.state.tray_now != EXTERNAL_MAIN_ID:
                            self.state.direct_rack_input_loaded = False
                elif self._is_dual_nozzle and 0 <= parsed_tray_now <= 3:
                    # First, check if we have a pending target that matches this slot
                    pending_target = self.state.pending_tray_target
                    if pending_target is not None:
                        # The same slot rule as the snow branch below: an AMS-HT
                        # (128-135) holds its one tray in slot 0.
                        pending_slot = local_slot(pending_target)
                        if pending_slot == parsed_tray_now:
                            # Slot matches our pending target - use the full global ID
                            logger.debug(
                                f"[{self.serial_number}] H2D tray_now disambiguation: "
                                f"slot {parsed_tray_now} matches pending_tray_target {pending_target} -> using global ID {pending_target}"
                            )
                            self.state.tray_now = pending_target
                            # Clear pending target now that load is confirmed
                            self.state.pending_tray_target = None
                        else:
                            # Slot doesn't match our pending target - something changed, use slot as-is
                            logger.warning(
                                f"[{self.serial_number}] H2D tray_now: slot {parsed_tray_now} doesn't match "
                                f"pending_tray_target {pending_target} (slot {pending_slot}) - using slot as global ID"
                            )
                            self.state.tray_now = parsed_tray_now
                            # Clear pending target since it's stale
                            self.state.pending_tray_target = None
                    else:
                        # No pending target - use h2d_extruder_snow for accurate disambiguation
                        # H2D sends snow field in device.extruder.info with AMS ID in high byte
                        active_ext = self.state.active_extruder  # 0=right, 1=left

                        # Best source: use snow value from device.extruder.info if available
                        snow_tray = self.state.h2d_extruder_snow.get(active_ext)
                        if snow_tray is not None and snow_tray != 255:
                            # snow_tray is already normalized to global ID
                            # Verify the slot matches what we see in tray_now
                            # Regular AMS: slot = global_id % 4; AMS HT (128-135): single slot = 0
                            snow_slot = local_slot(snow_tray) if snow_tray <= 135 else -1
                            if snow_slot == parsed_tray_now:
                                if self.state.tray_now != snow_tray:
                                    logger.debug(
                                        f"[{self.serial_number}] H2D tray_now from snow: "
                                        f"extruder[{active_ext}] snow={snow_tray} (slot {snow_slot})"
                                    )
                                self.state.tray_now = snow_tray
                            elif active_ext in self._snow_in_frame:
                                # This very frame says both, and they disagree: the nozzle's own snow is
                                # the nozzle's truth.
                                logger.debug(
                                    f"[{self.serial_number}] H2D tray_now: ams.tray_now slot {parsed_tray_now} "
                                    f"!= snow slot {snow_slot}, using snow value {snow_tray}"
                                )
                                self.state.tray_now = snow_tray
                            else:
                                # The snow is an earlier frame's and the slot does not fit it: one of the
                                # two is out of date and nothing here says which. The tray stays what it
                                # was (as before, when it was the snow's) and the report is not journalled.
                                logger.debug(
                                    f"[{self.serial_number}] H2D tray_now: ams.tray_now slot {parsed_tray_now} "
                                    f"!= earlier snow slot {snow_slot} ({snow_tray}) - unresolved, keeping "
                                    f"{self.state.tray_now}"
                                )
                                unresolved = True
                        else:
                            # Fallback: snow not available, use ams_extruder_map (less reliable)
                            # Find ALL AMS units on the active extruder
                            ams_on_extruder = []
                            for ams_id_str, ext_id in ams_map.items():
                                if ext_id == active_ext:
                                    try:
                                        ams_on_extruder.append(int(ams_id_str))
                                    except ValueError:
                                        pass  # Skip AMS IDs that aren't valid integers

                            if len(ams_on_extruder) == 1:
                                # Single AMS on this extruder - unambiguous
                                active_ams_id = ams_on_extruder[0]
                                # AMS-HT: single slot per unit, global ID = unit ID
                                fallback_tray = global_tray_id(active_ams_id, parsed_tray_now)
                                logger.debug(
                                    f"[{self.serial_number}] H2D tray_now fallback: "
                                    f"slot {parsed_tray_now} + single AMS {active_ams_id} -> global ID {fallback_tray}"
                                )
                                self.state.tray_now = fallback_tray
                            elif len(ams_on_extruder) > 1:
                                # Multiple AMS on this extruder - keep current if valid, else try to narrow down
                                current_tray = self.state.tray_now
                                # Determine which AMS unit and slot the current tray belongs to
                                if 0 <= current_tray <= 15:
                                    current_ams, current_slot = regular_slot_key(current_tray)
                                elif is_ams_ht_id(current_tray):
                                    current_ams = current_tray  # AMS-HT: ID = tray ID
                                    current_slot = 0
                                else:
                                    current_ams = -1
                                    current_slot = -1
                                if current_ams in ams_on_extruder and current_slot == parsed_tray_now:
                                    # Current is valid and matches slot - keep it
                                    logger.debug(
                                        f"[{self.serial_number}] H2D tray_now: multiple AMS {ams_on_extruder}, "
                                        f"keeping current {current_tray} (matches slot {parsed_tray_now})"
                                    )
                                else:
                                    # Filter candidates: AMS-HT (128-135) only valid for slot 0
                                    if parsed_tray_now > 0:
                                        candidates = [a for a in ams_on_extruder if a <= 3]
                                    else:
                                        candidates = ams_on_extruder
                                    if len(candidates) == 1:
                                        cand = candidates[0]
                                        resolved = global_tray_id(cand, parsed_tray_now)
                                        logger.debug(
                                            f"[{self.serial_number}] H2D tray_now: multiple AMS {ams_on_extruder}, "
                                            f"narrowed to AMS {cand} -> global ID {resolved}"
                                        )
                                        self.state.tray_now = resolved
                                    else:
                                        # The print's own live mapping may name the unit: asked only while
                                        # a print runs (an idle printer keeps the last print's), and only
                                        # of the units on this nozzle. It answers "which tray feeds now"
                                        # and never enters the slot-to-tray attribution.
                                        from_mapping = (
                                            self._resolve_local_slot_from_mapping(
                                                parsed_tray_now, self.state.raw_data.get("mapping"), set(candidates)
                                            )
                                            if self._was_running and not self._completion_triggered
                                            else None
                                        )
                                        if from_mapping is not None:
                                            logger.debug(
                                                f"[{self.serial_number}] H2D tray_now: multiple AMS {ams_on_extruder}, "
                                                f"slot {parsed_tray_now} -> global ID {from_mapping} (from mapping)"
                                            )
                                            self.state.tray_now = from_mapping
                                        else:
                                            # Genuinely ambiguous: the current tray is KEPT until the
                                            # nozzle's snow names one, and nothing is journalled. The
                                            # bare slot is never written down — it would be a tray of
                                            # AMS 0 (upstream #3242). BambuStudio derives no tray from
                                            # ``ams.tray_now`` on a multi-extruder printer at all
                                            # (DevExtruderSystem ParseV1_0 returns when the extruder
                                            # count is not 1; the tray comes from each extruder's
                                            # snow). Parity with both, read from code.
                                            logger.debug(
                                                f"[{self.serial_number}] H2D tray_now: multiple AMS {ams_on_extruder} on "
                                                f"extruder {active_ext}, slot {parsed_tray_now} is ambiguous without "
                                                f"snow, keeping {current_tray}"
                                            )
                                            unresolved = True
                            else:
                                # No AMS on this nozzle that the map knows of. The running print's
                                # own mapping may still name one tray at this slot (same rule as
                                # above: only while a print runs); otherwise the slot cannot be
                                # placed and the current tray is kept (upstream #3242).
                                from_mapping = (
                                    self._resolve_local_slot_from_mapping(
                                        parsed_tray_now, self.state.raw_data.get("mapping")
                                    )
                                    if self._was_running and not self._completion_triggered
                                    else None
                                )
                                if from_mapping is not None:
                                    logger.debug(
                                        f"[{self.serial_number}] H2D tray_now: no AMS on extruder {active_ext}, "
                                        f"slot {parsed_tray_now} -> global ID {from_mapping} (from mapping)"
                                    )
                                    self.state.tray_now = from_mapping
                                else:
                                    logger.debug(
                                        f"[{self.serial_number}] H2D tray_now: no AMS on extruder {active_ext}, "
                                        f"slot {parsed_tray_now} can't be placed without snow, keeping "
                                        f"{self.state.tray_now}"
                                    )
                                    unresolved = True
                elif not self._is_dual_nozzle and 0 <= parsed_tray_now <= 3:
                    # #1822: on an all-external-spool print the firmware still reports an AMS
                    # slot as tray_now (H2S, A2L); see ``_external_feed_tray``. The print-start
                    # seed of the tray log applies the same rule (#3832).
                    if self._external_feed_tray(parsed_tray_now) == 254:
                        if self.state.tray_now != 254:
                            logger.debug(
                                f"[{self.serial_number}] tray_now external-spool override (#1822): "
                                f"slot {parsed_tray_now} -> 254"
                            )
                        self.state.tray_now = 254
                    else:
                        # Single-nozzle printer with tray_now in 0-3 range.
                        # P2S (and possibly other models) with multiple AMS units sends LOCAL slot IDs
                        # in tray_now, not global tray IDs (#420). Use the MQTT mapping field
                        # (snow-encoded) to resolve the correct AMS unit.
                        ams_exist_raw = ams_data.get("ams_exist_bits", "0")
                        try:
                            ams_exist = int(ams_exist_raw, 16) if isinstance(ams_exist_raw, str) else int(ams_exist_raw)
                        except (ValueError, TypeError):
                            ams_exist = 0
                        num_ams = bin(ams_exist).count("1")

                        if self._has_a2l_am_unit and num_ams <= 1:
                            # A2L AMS-Lite (normalised unit 6): the firmware reports
                            # tray_now as a LOCAL 0-3 slot, so globalise to 24+slot —
                            # otherwise usage tracking keys the wrong spool (it would
                            # deduct from AMS 0's slot).
                            self.state.tray_now = global_tray_id(A2L_LITE_NORMALIZED_AMS_ID, parsed_tray_now)
                        elif num_ams > 1:
                            # Multiple AMS on single-nozzle - tray_now is likely a local slot ID.
                            # Cross-reference with MQTT mapping field to find the correct AMS unit.
                            if self._has_a2l_am_unit:
                                # A2L Lite + a regular AMS attached together is out of
                                # scope: the flat mapping ids are unknown for that combo
                                # and could collide with AMS 0. Fall through to the
                                # mapping-based resolve, but warn — a capture is needed.
                                logger.warning(
                                    "[%s] A2L AMS-Lite alongside another AMS unit is unsupported — "
                                    "tray_now resolution may be wrong (needs a mixed-setup capture)",
                                    self.serial_number,
                                )
                            mapping_raw = self.state.raw_data.get("mapping")
                            resolved = self._resolve_local_slot_from_mapping(parsed_tray_now, mapping_raw)
                            if resolved is not None:
                                if resolved != parsed_tray_now:
                                    logger.debug(
                                        f"[{self.serial_number}] Multi-AMS tray_now: "
                                        f"local slot {parsed_tray_now} -> global ID {resolved} (from mapping)"
                                    )
                                self.state.tray_now = resolved
                            else:
                                # No mapping available (not printing, or ambiguous) - use as-is.
                                # This matches the old behavior and is correct for AMS 0.
                                self.state.tray_now = parsed_tray_now
                        else:
                            # Single AMS - local slot 0-3 equals global ID
                            self.state.tray_now = parsed_tray_now
                else:
                    # tray_now > 3 means it's already a global ID, or 255 means unloaded
                    # Note: Do NOT clear pending_tray_target on tray_now=255 here.
                    # During filament change, the printer sends 255 first (unload), then the slot.
                    # We only clear pending_tray_target explicitly in ams_unload_filament().
                    # Trust the printer's reported value.
                    self.state.tray_now = parsed_tray_now

                # Track last valid tray for usage tracking (survives retract → 255 at print end)
                # Valid physical trays: 0-15 (regular AMS), 24-27 (A2L AMS-Lite,
                # normalised unit 6), 128-135 (AMS-HT), 254 (external spool)
                tn = self.state.tray_now
                if unresolved:
                    # Not a tray observation: journalled, it froze the spool of a tray that may not be
                    # feeding, read as a return to the source by the stale-refill proof, and closed an
                    # open runout tail as a false feed return.
                    logger.debug("[%s] tray_now slot %s unresolved - not journalled", self.serial_number, tn)
                elif self._is_journal_tray(tn):
                    # This packet's own layer: it is parsed after the tray branch, so the
                    # state still holds the layer of the packet before.
                    self._observe_journal_tray(tn, _packet_layer(printer_status))

                logger.debug("[%s] tray_now updated: %s", self.serial_number, self.state.tray_now)

            # NOTE: ams_status is parsed BEFORE tray_now (see above) to ensure correct
            # state when checking filament change mode for H2D disambiguation

            # P1S/P1P send partial updates without "ams" key - this is valid, not an error
            # We've already processed the status fields above, so just return if no ams list
            if ams_list is None:
                if "tray_exist_bits" not in ams_data:
                    logger.debug("[%s] AMS partial update (no tray data)", self.serial_number)
                    return
                ams_list = []  # presence-only pushes still describe physical slot changes
        elif isinstance(ams_data, list):
            ams_list = ams_data
            self._normalize_a2l_am_units(ams_list)
        else:
            logger.warning("[%s] Unexpected AMS data format: %s", self.serial_number, type(ams_data))
            return

        # Merge AMS data instead of replacing, to handle partial updates
        # During prints, the printer may only send updates for active AMS units
        # We need deep merging at the tray level to preserve fields like tray_sub_brands
        existing_ams = self.state.raw_data.get("ams")
        if not isinstance(existing_ams, list):
            existing_ams = []
        existing_by_id = {
            _ams_address_key(ams): ams for ams in existing_ams if isinstance(ams, dict) and ams.get("id") is not None
        }

        # Update existing units with new data, add new units
        for ams_unit in ams_list:
            ams_id = ams_unit.get("id")
            if ams_id is not None:
                unit_key = _ams_address_key(ams_unit)
                existing_unit = existing_by_id.get(unit_key)
                if existing_unit:
                    ams_unit = {**ams_unit, "id": existing_unit["id"]}
                if existing_unit and "tray" in ams_unit:
                    # Deep merge trays to preserve fields from previous updates
                    existing_trays = {
                        _ams_address_key(t): t for t in existing_unit.get("tray", []) if t.get("id") is not None
                    }
                    merged_trays = []
                    for new_tray in ams_unit.get("tray", []):
                        previous_tray = existing_trays.pop(_ams_address_key(new_tray), None)
                        if previous_tray is not None:
                            # Merge: start with existing, update with new non-empty values
                            merged_tray = previous_tray.copy()
                            # Detect slot-clearing updates (spool removal):
                            # When tray_type is explicitly empty, clear everything
                            # including RFID data (tag_uid/tray_uuid).
                            slot_clearing = new_tray.get("tray_type") == ""
                            # Some printers (e.g. H2D) only send {id, state} in
                            # incremental updates when a tray is not fully loaded.
                            # state=11 means loaded; other values (9=empty,
                            # 10=spool present but filament not in feeder) indicate
                            # the slot should be cleared.  Without this, old
                            # tray_type/tray_color persist indefinitely (#784).
                            #
                            # BUT this is regular-AMS semantics. An AMS-HT
                            # (single-tray high-temp dry box, id >= 128) reports
                            # its loaded tray as state=9, not 11 — it doesn't feed
                            # filament into a shared buffer the way a 4-slot AMS
                            # does. Applying the `state != 11 → empty` rule to an
                            # HT unit wiped a present spool on every power-on, when
                            # the printer sends a partial {id, state=9} for the HT
                            # tray (upstream #2594). Skip the state heuristic for
                            # HT units — a genuine HT spool removal still clears via
                            # the explicit tray_type=="" case above and the
                            # tray_exist_bits cleanup.
                            #
                            # A rack AMS (AMS 3H / 3P) is not a 4-slot buffer either
                            # (upstream f533e608d), so it is skipped the same way.
                            try:
                                _is_ht_unit = ams_type_of(int(ams_id), existing_unit.get("ams_type")) in (
                                    AmsType.N3S,
                                    AmsType.ZMULTI_A,
                                    AmsType.ZMULTI_B,
                                )
                            except (TypeError, ValueError):
                                _is_ht_unit = False
                            tray_state = new_tray.get("state")
                            if (
                                tray_state is not None
                                and tray_state != 11
                                and not _is_ht_unit
                                and "tray_type" not in new_tray
                                and merged_tray.get("tray_type")
                            ):
                                logger.info(
                                    "[%s] AMS %s tray %s: state=%s (not loaded) - clearing stale tray data",
                                    self.serial_number,
                                    ams_id,
                                    new_tray.get("id"),
                                    tray_state,
                                )
                                slot_clearing = True
                                # The incremental update only has {id, state} - inject
                                # empty values for all content fields so the merge loop
                                # below clears the stale data from merged_tray.
                                new_tray.update(
                                    {
                                        "tray_type": "",
                                        "tray_sub_brands": "",
                                        "tray_color": "",
                                        "tray_id_name": "",
                                        "tray_info_idx": "",
                                        "tag_uid": "0000000000000000",
                                        "tray_uuid": "00000000000000000000000000000000",
                                        "remain": 0,
                                        "k": None,
                                        "cali_idx": None,
                                    }
                                )
                            for key, value in new_tray.items():
                                # Fields that should always be updated (even with empty/zero values):
                                # - remain, k, id, cali_idx: status indicators where 0 is valid
                                # - tray_type, tray_sub_brands, tray_info_idx, tray_color,
                                #   tray_id_name: slot content indicators that must be cleared
                                #   when a spool is removed (fixes #147 - old AMS empty slot)
                                # NOTE: tag_uid and tray_uuid are NOT in always_update_fields.
                                # They are only cleared during spool removal (slot_clearing=True).
                                # Periodic AMS updates often include empty RFID fields which
                                # would overwrite valid data from the initial pushall.
                                always_update_fields = (
                                    "remain",
                                    "k",
                                    "id",
                                    "cali_idx",
                                    "tray_type",
                                    "tray_sub_brands",
                                    "tray_info_idx",
                                    "tray_color",
                                    "tray_id_name",
                                )
                                if (
                                    key in always_update_fields
                                    or slot_clearing
                                    or value
                                    not in (
                                        None,
                                        "",
                                        "0000000000000000",
                                        "00000000000000000000000000000000",
                                    )
                                ):
                                    merged_tray[key] = value
                            merged_trays.append(merged_tray)
                        else:
                            merged_trays.append(new_tray)
                    if merged_trays:
                        # A nonempty delta can report just the slot that changed.
                        merged_trays.extend(existing_trays.values())
                        merged_trays.sort(key=_ams_address_key)
                    # Update ams_unit with merged trays. Spread existing_unit
                    # FIRST so top-level fields the partial update omits —
                    # dry_time, info (which drives dry_status / dry_sub_status),
                    # humidity, temp — are preserved instead of dropped. The
                    # printer sends tray-bearing partials that carry no drying
                    # fields; without this, dry_time reads as absent → 0 and the
                    # falling-edge detector below fires a false "drying complete"
                    # (#1462). Mirrors the no-tray branch's merge semantics.
                    ams_unit = {**existing_unit, **ams_unit, "tray": merged_trays}
                elif existing_unit:
                    # Partial update without tray data: merge new fields into existing
                    # unit to preserve tray, sn, sw_ver, and other accumulated data.
                    ams_unit = {**existing_unit, **ams_unit}
                # The unit's AMS type (``info`` bits 0-3), kept across deltas that
                # carry no ``info`` — every tray number below depends on it.
                stamp_ams_type(ams_unit)
                existing_by_id[unit_key] = ams_unit

        # The merge keeps a unit the push does not list, so an AMS unplugged
        # while we run stayed on the card until a restart (upstream ad62d1063,
        # #3356). A unit goes only on the printer's own word in THIS push — and
        # only when the push carried a unit list at all: a presence-only push
        # reaches here with a list we made up.
        if isinstance(ams_data, dict) and isinstance(ams_data.get("ams"), list):
            listed = {_ams_address_key(unit) for unit in ams_list if isinstance(unit, dict)}
            for gone_key in existing_by_id.keys() - listed:
                gone_id = existing_by_id[gone_key]["id"]
                if unit_reported_absent(
                    gone_id,
                    ams_list,
                    ams_data.get("ams_exist_bits"),
                    existing_by_id[gone_key].get("ams_type"),
                ):
                    logger.info("[%s] AMS %s is no longer attached; leaving the card", self.serial_number, gone_id)
                    del existing_by_id[gone_key]

        # Convert back to list, sorted by ID for consistent ordering
        merged_ams = [existing_by_id[key] for key in sorted(existing_by_id)]

        # Empty-slot cleanup via tray_exist_bits (#147, #1322, #765, #1365).
        # Shared with the VP bridge cache so the slicer-facing view stays in
        # sync with BamDude's AMS card (upstream Bambuddy #1726). See the
        # helper's docstring for the full rationale and the printer-shutdown
        # guard.
        # The slot masks (upstream #3131, G02 C25): which slots hold a spool, which the AMS has read and which it is
        # reading. From the printer's status only (a command's acknowledgement is not its status).
        if isinstance(ams_data, dict) and presence_is_status:
            for mask_key in ("tray_exist_bits", "tray_read_done_bits", "tray_reading_bits"):
                if mask_key in ams_data:
                    setattr(self.state, mask_key, parse_mask(ams_data[mask_key]))
        if isinstance(ams_data, dict):
            apply_tray_exist_bits(
                merged_ams,
                ams_data.get("tray_exist_bits"),
                power_on_flag=ams_data.get("power_on_flag", True),
                ams_exist_bits=ams_data.get("ams_exist_bits"),
                log_label=self.serial_number,
                annotate_exists=True,
            )

        self.state.raw_data["ams"] = merged_ams
        stock_payload = ams_data
        if (
            presence_is_status
            and self.state.connected
            and isinstance(ams_data, dict)
            and ams_data.get("power_on_flag") is False
            and isinstance(printer_status, dict)
            and printer_status.get("gcode_state")
            in ("IDLE", "RUNNING", "PAUSE", "FINISH", "FAILED", "PREPARE", "SLICING")
            and all(
                isinstance(printer_status.get(k), (int, float))
                and not isinstance(printer_status[k], bool)
                and math.isfinite(printer_status[k])
                and printer_status[k] > 0
                for k in ("nozzle_temper", "bed_temper")
            )
        ):
            # This flag is "read AMS on startup", not the printer's power.
            # A live status carrying both physical temperature measurements
            # disproves the shutdown interpretation. Admit this empty baseline
            # ONLY for stock insertion tracking; keep the shared cache/VP
            # shutdown guard unchanged. Sparse reports/ACKs cannot override it.
            stock_payload = {**ams_data, "power_on_flag": True}
        inserted = self._stock_spool_insertions(merged_ams, stock_payload) if presence_is_status else []

        # ⚠️ Derived BEFORE the falling-edge detector below, which reads
        # ``dry_status`` to tell a finished cycle from a transient zero. It
        # used to sit further down, where the detector could not see it.
        # Extract drying status from info hex string and dry_sf_reason per AMS unit
        # BambuStudio DevFilaSystem.cpp parses info bits:
        #   dry_status     = get_flag_bits(info, 4, 4)   // bits 4-7
        #   dry_sub_status = get_flag_bits(info, 22, 4)  // bits 22-25
        for ams_unit in merged_ams:
            info = ams_unit.get("info")
            if info is not None:
                try:
                    info_val = int(str(info), 16)
                    ams_unit["dry_status"] = (info_val >> 4) & 0xF
                    ams_unit["dry_sub_status"] = (info_val >> 22) & 0xF
                except (ValueError, TypeError):
                    pass  # Skip unparseable info values
            # dry_sf_reason is a per-unit array of cannot-dry reason codes
            if "dry_sf_reason" in ams_unit:
                sf_reason = ams_unit["dry_sf_reason"]
                if isinstance(sf_reason, list):
                    ams_unit["dry_sf_reason"] = [
                        int(r) for r in sf_reason if isinstance(r, int) or (isinstance(r, str) and r.isdigit())
                    ]
                else:
                    ams_unit["dry_sf_reason"] = []
            # A rack AMS dries in a zone (AMS 3H) or through the P3C "ht" module: its
            # dryer's fields become the unit's, so the cycle detector, the blockers
            # and the badge below read it as any unit (``direct_rack.lift_rack_drying``).
            _typed = unit_type(ams_unit)
            if _typed is not None and is_zmulti(_typed[1]):
                from backend.app.utils.direct_rack import lift_rack_drying

                lift_rack_drying(ams_unit, _typed[1], self.state.ht_dryer)

        # The units whose countdown the printer reported itself, read once for
        # the three readers below; the P3C module's report is then used up.
        own_dry_times = self._units_carrying_dry_time(ams_list, merged_ams)
        self._ht_dry_time_fresh = False

        # A command's echo is not the printer's status: only a status frame
        # may say a countdown is - or is no longer - parked.
        if presence_is_status:
            self._observe_dry_countdowns(merged_ams, own_dry_times)

        # Detect AMS drying-complete falling edge per-unit (#1349). When an
        # AMS's ``dry_time`` transitions from >0 to 0 the cycle just
        # finished — fire the callback so smart-plug auto-off-after-drying
        # can run. Works identically for queue-triggered, ambient, and
        # manual drying because we observe the firmware-reported state,
        # not our own intent. The countdown is remembered with or without a
        # callback: what a unit read when the printer went out of sight is
        # what decides how its cycle ended (upstream #3662).
        for ams_unit in merged_ams:
            try:
                ams_id = int(ams_unit.get("id", -1))
            except (TypeError, ValueError):
                continue
            if ams_id < 0:
                continue
            # Only evaluate the edge when this update carries an explicit
            # dry_time. An absent / unparseable value is NOT zero — treating
            # it as 0 lets a tray-only partial fake a drying-complete edge
            # (#1462). Skip without touching the remembered value so the
            # next update that DOES carry dry_time sees the true previous.
            raw_dry_time = ams_unit.get("dry_time")
            if raw_dry_time is None:
                continue
            try:
                current = int(raw_dry_time)
            except (TypeError, ValueError):
                continue
            # ⚠️ A ``dry_time`` of 0 means "finished" only when the unit
            # is not also reporting a live phase. Between accepting the
            # command and settling its countdown the firmware publishes one
            # transient zero while the AMS is still Checking — upstream
            # #2759 caught a 720 → 0 → 719 sequence one minute into a
            # 12-hour cycle. Taken at face value that dropped the cached
            # target (so the badge fell back to guessing, and a PLA cycle
            # read "PETG @ 65°C") and fired on_drying_complete, which is
            # what schedules smart-plug auto-off — power cut one minute
            # into a twelve-hour dry.
            if current == 0 and ams_unit.get("dry_status") in _ACTIVE_DRY_STATUSES:
                # Leave the remembered value alone, exactly as the absent-
                # dry_time skip above does: whichever push ends the cycle
                # for real must still see a non-zero previous.
                logger.debug(
                    "[%s] AMS %d reported dry_time 0 in phase %s - cycle still live, ignoring",
                    self.serial_number,
                    ams_id,
                    ams_unit.get("dry_status"),
                )
                continue
            previous = self._previous_dry_times.get(ams_id, 0)
            self._previous_dry_times[ams_id] = current
            # Only a frame naming the unit's countdown itself answers for the
            # gap: a merged value is what we remembered from before it.
            cut_off = ams_id in own_dry_times and self._dry_end_was_cut_off(ams_id, previous, current)
            if previous > 0 and current == 0:
                if cut_off:
                    # Not a finished cycle: nothing may act on it as one, as the
                    # drying auto-off did by switching the plug off again a few
                    # minutes after the power came back (#3662). Its end is still
                    # recorded (``_observe_dry_cycles``): the cycle is over.
                    self._drying_targets.pop(ams_id, None)
                    self._dry_cut_off.add(ams_id)
                    logger.info(
                        "[%s] AMS %d drying was cut off while the printer was out of sight, with %d minutes "
                        "still on the clock (power loss?); not treated as a finished cycle",
                        self.serial_number,
                        ams_id,
                        previous,
                    )
                    continue
                logger.info(
                    "[%s] AMS %d drying complete (dry_time %d → 0)",
                    self.serial_number,
                    ams_id,
                    previous,
                )
                if self.on_drying_complete:
                    self.on_drying_complete(ams_id)

        # The drying-cycle record behind "last dried" on a spool. A command's
        # acknowledgement is not the printer's status, so only a status frame
        # is read; before the cached targets are dropped below, because a
        # cycle's record copies its target when the countdown starts.
        if presence_is_status:
            self._observe_dry_cycles(
                merged_ams, own_dry_times, ams_data.get("ams_exist_bits") if isinstance(ams_data, dict) else None
            )

        # Drop cached drying-target params for any AMS that has stopped drying
        # (dry_time back to 0), so the badge stops advertising a finished cycle.
        # Runs independently of the on_drying_complete callback above — the badge
        # already hides itself once dry_time hits 0, this is cache hygiene.
        if self._drying_targets:
            for ams_unit in merged_ams:
                raw_dry = ams_unit.get("dry_time")
                if raw_dry is None:
                    continue
                # ⚠️ Gated on the phase for the same reason as the edge above,
                # and it matters MORE here: dropping the cache is what left the
                # badge guessing the filament from tray 1 for the remaining
                # eleven hours of the cycle.
                if ams_unit.get("dry_status") in _ACTIVE_DRY_STATUSES:
                    continue
                try:
                    if int(raw_dry) == 0:
                        self._drying_targets.pop(int(ams_unit.get("id", -1)), None)
                except (TypeError, ValueError):
                    continue

        # Apply cached AMS firmware/SN from get_version (handles ordering and id type mismatches)
        self._apply_ams_version_cache(merged_ams)
        # Update timestamp for RFID refresh detection (frontend can detect "new data arrived")
        self.state.last_ams_update = time.time()
        logger.debug("[%s] Merged AMS data: %s new units, %s total", self.serial_number, len(ams_list), len(merged_ams))

        # Extract ams_extruder_map from each AMS unit's info field
        # BambuStudio DevFilaSystem.cpp parses info as hex string:
        #   type_id    = get_flag_bits(info, 0, 4)   // bits 0-3: AMS type
        #   extruder_id = get_flag_bits(info, 8, 4)  // bits 8-11: extruder assignment
        # where get_flag_bits uses std::stoull(str, nullptr, 16) - hex parsing.
        #   bind_switch_in = get_flag_bits(info, 24, 4)  // bits 24-27: FTS inlet
        # extruder_id: 0=right/main, 1=left/deputy, 0xE=routing is not fixed
        #
        # On a Filament Track Switch machine 0xE is the normal steady state: the
        # AMS sits on a switch INLET and reaches both nozzles through it, and bits
        # 24-27 name that inlet — 0 = In-B, 1 = In-A (BS SwitchPos, ordered
        # B-then-A). Recorded here unconditionally; ``utils/fila_switch`` gates it
        # on the switch being installed, which this frame may only report later.
        # A unit back on a real extruder drops its inlet, as BS resets it.
        #
        # Use merged_ams (not ams_list) to avoid partial MQTT updates overwriting
        # the full map. Merge into existing map to preserve entries from prior updates.

        ams_extruder_map = dict(self.state.ams_extruder_map) if self.state.ams_extruder_map else {}
        inlet_seen = dict(self.state.ams_switch_inlet_seen)
        for ams_unit in merged_ams:
            ams_id = ams_unit.get("id")
            info = ams_unit.get("info")
            if is_zmulti(ams_unit.get("ams_type")):
                # A rack AMS: slot k feeds PrintTool k of the one toolhead, not
                # "one extruder per unit" — it has no entry in the map.
                continue
            if ams_id is not None and info is not None:
                try:
                    # info is a hex-encoded string in MQTT JSON (e.g. "10001003")
                    info_val = int(str(info), 16)
                    # Extract 4 bits starting at bit 8 for extruder assignment
                    extruder_id = (info_val >> 8) & 0xF
                    if extruder_id == 0xE:
                        inlet = {0: "B", 1: "A"}.get((info_val >> 24) & 0xF)
                        if inlet is None:
                            inlet_seen.pop(str(ams_id), None)
                        else:
                            inlet_seen[str(ams_id)] = inlet
                        continue
                    inlet_seen.pop(str(ams_id), None)
                    ams_extruder_map[str(ams_id)] = extruder_id
                    logger.debug(f"[{self.serial_number}] AMS {ams_id} info=0x{info} -> extruder {extruder_id}")
                except (ValueError, TypeError):
                    pass  # Skip AMS units with unparseable info bitmask values
        if ams_extruder_map:
            self.state.raw_data["ams_extruder_map"] = ams_extruder_map
            self.state.ams_extruder_map = ams_extruder_map
            logger.debug("[%s] ams_extruder_map: %s", self.serial_number, ams_extruder_map)
        if inlet_seen != self.state.ams_switch_inlet_seen:
            logger.debug("[%s] AMS switch inlets: %s", self.serial_number, inlet_seen)
            self.state.ams_switch_inlet_seen = inlet_seen

        # Create a hash of relevant AMS data to detect changes.
        #
        # Hash the MERGED state, not the raw incoming payload. A removal that the
        # firmware signals ONLY through tray_exist_bits — still echoing the old
        # tray_type, tag_uid and remain in the payload, which is exactly what an
        # AMS-HT does — is cleared in merged_ams by apply_tray_exist_bits above,
        # while the raw payload's fields sit unchanged. A raw-based hash missed
        # this removal and left the spool bound to the empty slot (upstream #2670).
        # Include the filament family: support and ordinary PLA can have the
        # same reported tray_type but require different slot types.
        # Color can arrive after the first tray report and affect spool identity
        # even when the other fields stay the same.
        #
        # merged_ams also always spans every unit, so a partial single-unit
        # update cannot hash differently from a full pushall carrying the same
        # state — which a raw-based hash would.
        ams_hash_data = []
        for ams_unit in merged_ams:
            for tray in ams_unit.get("tray", []):
                # Include fields that matter for filament tracking
                ams_hash_data.append(
                    f"{ams_unit.get('id')}:{tray.get('id')}:"
                    f"{tray.get('tray_type')}:{tray.get('tag_uid')}:{tray.get('remain')}:{tray.get('tray_info_idx') or ''}"
                    f":{wire_tray_color(tray.get('tray_color'))}"
                )
        ams_hash = hashlib.md5(":".join(ams_hash_data).encode(), usedforsecurity=False).hexdigest()

        # Only trigger callback if AMS data actually changed
        if ams_hash != self._previous_ams_hash:
            self._previous_ams_hash = ams_hash
            if self.on_ams_change:
                logger.debug("[%s] AMS data changed, triggering sync callback", self.serial_number)
                # Pass merged AMS data (not raw ams_list) - partial MQTT updates
                # may lack fields like 'remain' that the merged state preserves
                self.on_ams_change(merged_ams)

        # Separate from the content hash: an untagged same-colour refill can
        # change ONLY the presence bit. Seed each connection, never infer an
        # insertion from the first snapshot or a cached ``exists`` value.
        if self.on_spool_inserted:
            for event in inserted:
                self.on_spool_inserted(event)

        # Upstream #2582: read-back check runs on EVERY AMS push, not just hash
        # changes. Calibration indices are outside the change hash, and a later
        # identical report can confirm an assignment already echoed by the tray.
        if self._pending_assignments:
            self._check_assignment_verifications()

    def _stock_spool_insertions(self, units: list, payload) -> list[dict]:
        if self._stock_presence_generation != self.state.connection_generation:
            self._stock_presence_generation = self.state.connection_generation
            self._stock_presence.clear()
            self._stock_presence_bits = None
            self._stock_pending_presence.clear()
        if not isinstance(payload, dict):
            return []
        bits = payload.get("tray_exist_bits")
        # A firmware presence push can precede discovery of the AMS units.
        # Retain that real observation even when there are no tray rows yet.
        # The canonical helper validates masks and ignores shutdown/unknown
        # reports; never seed from cached tray content or a command ACK.
        probe = [{"id": 0, "tray": [{"id": 0}]}]
        apply_tray_exist_bits(
            probe,
            bits,
            power_on_flag=payload.get("power_on_flag", True),
            ams_exist_bits=payload.get("ams_exist_bits"),
            annotate_exists=True,
        )
        valid_bits = isinstance(probe[0]["tray"][0].get("exists"), bool)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self._stock_pending_presence = [
            p for p in self._stock_pending_presence if 0 <= (now - p["observed_at"]).total_seconds() <= 30
        ]
        if not valid_bits:
            # Metadata may follow an already witnessed bit edge in a separate
            # status push. An explicitly invalid/shutdown mask still vetoes it.
            if "tray_exist_bits" in payload:
                self._stock_pending_presence.clear()
                return []
            if not self._stock_pending_presence:
                return []
        else:
            if self._stock_presence_bits is not None and self._stock_presence_bits != bits:
                self._stock_pending_presence.append(
                    {"before": self._stock_presence_bits, "after": bits, "observed_at": now, "seen": set()}
                )
                self._stock_pending_presence = self._stock_pending_presence[-32:]
            self._stock_presence_bits = bits
        # Reuse the canonical firmware bit layout, but never feed cached presence
        # annotations back into the decision. Invalid/missing bits produce none.
        fresh = [
            {"id": u.get("id"), "tray": [{"id": t.get("id")} for t in u.get("tray", []) if isinstance(t, dict)]}
            for u in units
            if isinstance(u, dict)
        ]
        apply_tray_exist_bits(
            fresh,
            self._stock_presence_bits,
            annotate_exists=True,
        )
        current = {
            (int(u["id"]), int(t["id"])): t["exists"]
            for u in fresh
            for t in u["tray"]
            if isinstance(t.get("exists"), bool)
        }
        pending = {}
        for observation in self._stock_pending_presence:
            before = [{"id": u["id"], "tray": [dict(t) for t in u["tray"]]} for u in fresh]
            after = [{"id": u["id"], "tray": [dict(t) for t in u["tray"]]} for u in fresh]
            apply_tray_exist_bits(before, observation["before"], annotate_exists=True)
            apply_tray_exist_bits(after, observation["after"], annotate_exists=True)
            for prior_unit, next_unit in zip(before, after, strict=True):
                for prior, next_tray in zip(prior_unit["tray"], next_unit["tray"], strict=True):
                    if not isinstance(prior.get("exists"), bool):
                        continue
                    key = (int(prior_unit["id"]), int(prior["id"]))
                    if key in observation["seen"] or key not in current:
                        continue
                    observation["seen"].add(key)
                    if prior.get("exists") is False and next_tray.get("exists") is True and current[key]:
                        pending[key] = observation["observed_at"]
        if not valid_bits:
            # Only the recent witnessed insertion may annotate a late-discovered
            # slot. No default/cached tray shape can manufacture an observation.
            for unit in units:
                if not isinstance(unit, dict):
                    continue
                for tray in unit.get("tray", []):
                    if not isinstance(tray, dict):
                        continue
                    # Only IDs already validated by the canonical bit decoder
                    # may receive a deferred observation.
                    if any(str(unit.get("id")) == str(a) and str(tray.get("id")) == str(t) for a, t in pending):
                        tray["exists"] = True
        events = []
        for unit in fresh:
            for tray in unit["tray"]:
                present = tray.get("exists")
                if not isinstance(present, bool):
                    continue
                key = (int(unit["id"]), int(tray["id"]))
                previous = self._stock_presence.get(key)
                self._stock_presence[key] = present
                if previous is None and present and key not in pending:
                    logger.info(
                        "[%s] Stock presence baseline AMS%s-T%s generation=%s: already present; not an insertion",
                        self.serial_number,
                        key[0],
                        key[1],
                        self.state.connection_generation,
                    )
                if key in pending:
                    self._stock_insertion_sequence += 1
                    events.append(
                        {
                            "ams_id": key[0],
                            "tray_id": key[1],
                            "generation": self.state.connection_generation,
                            "sequence": self._stock_insertion_sequence,
                            "observed_at": pending[key],
                        }
                    )
        return events

    def register_assignment_verification(
        self,
        ams_id: int,
        tray_id: int,
        tray_info_idx: str,
        tray_color: str,
        cali_idx: int | None,
    ) -> None:
        """Record an assignment we just pushed so subsequent AMS telemetry can
        confirm the tray actually accepted it (upstream #2582).

        Called right after ``ams_set_filament_setting`` + ``extrusion_cali_sel``.
        ``tray_info_idx`` is the primary signal — the slicer/printer echoes the
        accepted filament id back in the per-tray push, so a match means the
        setting landed. ``cali_idx`` (when >= 0) is verified as a secondary signal
        so we can specifically flag "filament loaded but K-profile not applied".

        A blank ``tray_info_idx`` means we had nothing resolvable to send, so
        there is nothing to verify and no record is stored.
        """
        want_idx = (tray_info_idx or "").strip().upper()
        if not want_idx:
            return
        self._pending_assignments[(ams_id, tray_id)] = {
            "tray_info_idx": want_idx,
            "tray_color": (tray_color or "").strip().upper(),
            "cali_idx": cali_idx,
            "deadline": time.monotonic() + self.ASSIGNMENT_VERIFY_TIMEOUT,
            "last_seen_idx": None,
        }

    def note_assignment_cali_idx(self, ams_id: int, tray_id: int, cali_idx: int | None) -> None:
        """Attach the K-profile index actually pushed to a pending verification.

        BamDude divergence from upstream #2582: our assign path delegates the
        ``extrusion_cali_sel`` push to ``calibration_service.
        apply_active_calibration_to_slot``, which re-resolves the LIVE ``cali_idx``
        against the printer's current K-profile list (the stored one is only a
        hint), so the caller that registers the verification doesn't know it yet.
        This lets the calibration helper hand the value back, enabling the
        secondary "filament loaded but K-profile not applied" check. No-op when
        no verification is pending for that slot.
        """
        pending = self._pending_assignments.get((ams_id, tray_id))
        if pending is not None:
            pending["cali_idx"] = cali_idx

    def _find_verify_tray(self, ams_id: int, tray_id: int, external_trays: list | None = None) -> dict | None:
        """Locate the live tray dict for a pending verification.

        External spools (``ams_id`` 255) are matched in the current status
        report by global IDs 254/255. Regular and HT trays live in the AMS cache. HT units
        report a single tray whose id may not equal the logical ``tray_id``, so
        fall back to the sole tray when an id match fails.
        """
        raw = self.state.raw_data or {}
        if ams_id == 255:
            want_ext = str(external_tray_id(tray_id))
            for vt in external_trays or []:
                if isinstance(vt, dict) and str(vt.get("id")) == want_ext:
                    return vt
            if self._is_dual_nozzle or is_dual_nozzle_model(self.model):
                return None
            cached = raw.get("vt_tray") or []
            if (
                external_trays
                and len(external_trays) == len(cached) == 1
                and isinstance(external_trays[0], dict)
                and external_trays[0].get("id") is None
                and isinstance(cached[0], dict)
                and str(cached[0].get("id")) == want_ext
            ):
                # The cached slot addresses an ID-less delta. Its preset is not
                # an observation in this frame.
                return external_trays[0]
            return None
        for unit in raw.get("ams", []) or []:
            if str(unit.get("id")) != str(ams_id):
                continue
            trays = unit.get("tray", []) or []
            for tray in trays:
                if str(tray.get("id")) == str(tray_id):
                    return tray
            if ams_type_of(ams_id, unit.get("ams_type")) == AmsType.N3S and len(trays) == 1:
                return trays[0]
            return None
        return None

    def _check_assignment_verifications(self, *, external_trays: list | None = None) -> None:
        """Compare each pending assignment against live tray telemetry and fire
        ``on_assignment_verified`` on a match or once the deadline passes.

        An AMS push checks internal slots. An external status report checks only
        the external slots it names or unambiguously updates. Only current
        external preset evidence can confirm the assignment.
        """
        now = time.monotonic()
        for key, want in list(self._pending_assignments.items()):
            ams_id, tray_id = key
            if (ams_id == 255) != (external_trays is not None):
                continue
            tray = self._find_verify_tray(ams_id, tray_id, external_trays)
            if ams_id == 255 and tray is None:
                continue
            actual_idx = str((tray or {}).get("tray_info_idx") or "").strip().upper()
            if tray is not None and actual_idx:
                want["last_seen_idx"] = actual_idx
            if actual_idx and actual_idx == want["tray_info_idx"]:
                self._pending_assignments.pop(key, None)
                kprofile_applied = True
                want_cali = want.get("cali_idx")
                if want_cali is not None and want_cali >= 0:
                    kprofile_applied = tray.get("cali_idx") == want_cali
                self._fire_assignment_verified(
                    ams_id,
                    tray_id,
                    True,
                    {"tray_info_idx": actual_idx, "kprofile_applied": kprofile_applied},
                )
            elif now >= want["deadline"]:
                self._pending_assignments.pop(key, None)
                self._fire_assignment_verified(
                    ams_id,
                    tray_id,
                    False,
                    {
                        "expected_tray_info_idx": want["tray_info_idx"],
                        "actual_tray_info_idx": want.get("last_seen_idx"),
                        # True when we saw the tray at least once (so the push
                        # channel is alive and the printer really stored a
                        # different/blank id) vs never observing it at all.
                        "saw_tray": want.get("last_seen_idx") is not None,
                    },
                )

    def _fire_assignment_verified(self, ams_id: int, tray_id: int, verified: bool, detail: dict) -> None:
        if verified:
            logger.info(
                "[%s] Assignment verified: AMS%d-T%d now reports %s (kprofile_applied=%s)",
                self.serial_number,
                ams_id,
                tray_id,
                detail.get("tray_info_idx"),
                detail.get("kprofile_applied"),
            )
        else:
            logger.warning(
                "[%s] Assignment NOT confirmed: AMS%d-T%d expected %s, tray shows %s (saw_tray=%s)",
                self.serial_number,
                ams_id,
                tray_id,
                detail.get("expected_tray_info_idx"),
                detail.get("actual_tray_info_idx"),
                detail.get("saw_tray"),
            )
        if self.on_assignment_verified:
            try:
                self.on_assignment_verified(ams_id, tray_id, verified, detail)
            except Exception:
                logger.exception("[%s] on_assignment_verified callback failed", self.serial_number)

    def _parse_extruder_slots(self, data: dict) -> None:
        """Read which AMS slot each hotend is fed from — ``device.extruder.info``.

        A payload without the block keeps the previous answer: a partial push
        carrying only temperatures must not read as "both hotends are empty".
        """
        device = data.get("device")
        extruder = device.get("extruder") if isinstance(device, dict) else None
        info = extruder.get("info") if isinstance(extruder, dict) else None
        if not isinstance(info, list) or not info:
            return
        observation = (
            (self.state.connection_generation, datetime.now(timezone.utc).replace(tzinfo=None))
            if is_printer_status_frame(data)
            else None
        )
        slots: dict[int, ExtruderSlot] = {}
        for entry in info:
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            try:
                ext_id = int(entry["id"])
                snow = int(entry.get("snow", _EXTRUDER_SLOT_EMPTY))
                flags = int(entry.get("info", 0) or 0)
            except (TypeError, ValueError):
                continue
            parts = wire_parts(snow, unit_byte=True) if snow != _EXTRUDER_SLOT_EMPTY else None
            ams_id, slot_id = parts if parts is not None else (None, None)
            slots[ext_id] = ExtruderSlot(
                ams_id=ams_id,
                slot_id=slot_id,
                has_filament=bool(flags & 0b10),
                status_observation=observation if 0 <= snow < _EXTRUDER_SLOT_EMPTY else None,
            )
        if slots:
            self.state.extruder_slots = slots

    def _setup_attempt_frame(self, data: dict, previous_run_id: str | None):
        """Read one frame for the armed setup attempt; consume it on its terminal or D1.

        Returns None (no decision: an ack, a frame without its own state, another print's
        frame, a status of the attempt) or ``(status, attempt)`` once the attempt ended,
        ``status`` None for PREPARE/SLICING -> IDLE, which closes nothing (owner, D1).
        The outcome follows the attempt's own last status, not ``_previous_gcode_state``.
        """
        from backend.app.services.print_observation import run_id

        attempt = self._setup_attempt
        if attempt is None or not is_printer_status_frame(data):
            return None
        packet_id = run_id(data.get("subtask_id"))
        if packet_id and packet_id != attempt.run_id:
            if attempt.run_id is not None:
                return None
            if packet_id in (previous_run_id, self._retired_run_id) or packet_id in self._consumed_attempt_ids:
                return None
            attempt.run_id = packet_id
        if data.get("gcode_file"):
            attempt.filename = data["gcode_file"]
        if data.get("subtask_name"):
            attempt.subtask_name = data["subtask_name"]
        # Its HMS channels are read after this frame's parse (``_absorb_setup_attempt_hms``).
        self._setup_attempt_hms_frame = attempt
        if "total_layer_num" in data:
            try:
                total = int(data["total_layer_num"])
            except (TypeError, ValueError):
                total = 0
            attempt.total_layers = total if total > 0 else None
        state = data.get("gcode_state")
        if state in ("PREPARE", "SLICING", "PAUSE"):
            attempt.last_state = state
            return None
        if state not in ("FAILED", "FINISH", "IDLE"):
            # RUNNING is the start window's to judge; one that is no start keeps the last status.
            return None
        if state == "FAILED":
            status = "failed"
        elif state == "FINISH":
            status = "completed"
        else:
            status = "aborted" if attempt.last_state == "PAUSE" else None
        self._setup_attempt = None
        if status is None:
            # D1 closes nothing, but the attempt is over: no older rule may close it later.
            self._completion_triggered = True
        if attempt.run_id is not None:
            self._consumed_attempt_ids.add(attempt.run_id)
            if self._pending_start_id == attempt.run_id:
                self._pending_start_id = None
        return status, attempt

    def _hms_errors_payload(self, errors: list[HMSError] | None = None) -> list[dict]:
        """HMS errors (by default the live list) as the completion event carries them."""
        return [
            {
                "code": e.code,
                "attr": e.attr,
                "module": e.module,
                "severity": e.severity,
                "full_code": e.full_code,
            }
            for e in (self.state.hms_errors if errors is None else errors) or []
        ]

    def _setup_attempt_hms(self, attempt: SetupAttempt) -> list[HMSError]:
        """The attempt's own HMS: its last array report less what is hidden now, then its register value."""
        errors = [e for e in attempt.hms_array or [] if e.full_code not in self.muted_hms_codes]
        scalar = attempt.hms_scalar
        if scalar is not None and scalar.short_code not in {e.short_code for e in errors}:
            errors.append(scalar)
        return errors

    def _absorb_setup_attempt_hms(self, register_entry: HMSError | None, register_moved: bool) -> None:
        """After the parse, record this frame's register value for the attempt (its array: at the rebuild)."""
        attempt = self._setup_attempt_hms_frame
        self._setup_attempt_hms_frame = None
        if attempt is None:
            return
        if register_moved:
            attempt.hms_scalar = register_entry

    def _complete_setup_attempt(self, status: str, attempt: SetupAttempt, data: dict) -> None:
        """Report a setup attempt's end once, with the attempt's own identity and figures.

        It never printed a layer: its counters are zero, never the previous print's that the
        live state still holds -- nor a layer its own frames repeat, which in preparation is the
        previous print's (a full report during a pause, upstream #3317's held layer). A print whose
        every RUNNING frame this client missed (a reconnect, a lost delta) ends here too and reads as
        one before its first layer: a known limit, rarer than the held layer it guards against
        (G09 review r5). Everything after the event is the ordinary terminal's path.
        """
        # The previous print's faults are not this attempt's reason: only the channels it reported.
        hms_errors = self._setup_attempt_hms(attempt)
        cancelled_on_printer = bool(status == "failed" and self._cancel_echo_seen and not hms_errors)
        self._cancel_echo_seen = False
        logger.info(
            "[%s] PRINT COMPLETE detected before the first RUNNING - status: %s, file: %s, subtask: %s, id: %s",
            self.serial_number,
            status,
            attempt.filename,
            attempt.subtask_name,
            attempt.run_id,
        )
        if status == "completed" and self.on_finish_photo_moment:
            self.on_finish_photo_moment(
                {
                    "trigger": "finish_state",
                    "filename": attempt.filename,
                    "subtask_name": attempt.subtask_name,
                    "subtask_id": attempt.run_id,
                    "timelapse_was_active": False,
                }
            )
        self._completion_triggered = True
        self._was_running = False
        self._timelapse_during_print = False
        self.state.current_project_url = None
        self.on_print_complete(
            {
                "status": status,
                "filename": attempt.filename,
                "subtask_name": attempt.subtask_name,
                "subtask_id": attempt.run_id,
                "raw_data": data,
                "timelapse_was_active": False,
                "cancelled_on_printer": cancelled_on_printer,
                "hms_errors": self._hms_errors_payload(hms_errors),
                "ams_mapping": self._captured_ams_mapping,
                "last_progress": 0.0,
                "last_layer_num": 0,
                **terminal_snapshot_fields(
                    layer_num=0,
                    total_layers=attempt.total_layers or 0,
                    progress=0.0,
                    progress_counts_start=progress_includes_start_sequence(self.model),
                ),
            }
        )
        self._captured_ams_mapping = None
        self._captured_print_param = None

    def _update_state(self, data: dict):
        """Update printer state from message data."""
        _previous_state = self.state.state

        # Calibration capability flags from push (m062 / Plan 1). Modern
        # firmware sends explicit boolean fields; legacy X1 advertises via
        # ``func`` bitfield bits 15 (flow) / 16 (PA).
        if isinstance(data.get("support_pa_calibration"), bool):
            self.state.is_support_pa_calibration = bool(data["support_pa_calibration"])
        if isinstance(data.get("support_auto_flow_calibration"), bool):
            self.state.is_support_auto_flow_calibration = bool(data["support_auto_flow_calibration"])
        # ⚠️ This used to read a top-level ``func`` int at bits 15/16, citing BS.
        # There is no such field: BS never reads a top-level ``func`` (its only
        # ``"func"`` is ``part.func`` INSIDE an airduct part), and the two bit
        # positions belong to two different fields it does read. It also OR'd,
        # so a capability once seen could never be withdrawn.
        #
        # BS has three sources, later parse winning (DeviceManager.cpp):
        #
        #   home_flag  bit 15 -> flow, bit 16 -> pa   (legacy, parse_home_flag)
        #   fun        bit  6 -> flow, bit  7 -> pa   (new protocol, hex string)
        #   json ``support_flow_calibration`` -> pa   (see note below)
        #
        # and clamps each of the first two — see _apply_series_calibration_clamps.
        # BS also honours a literal push field of the same name (its third
        # source besides home_flag bit 22 and fun bit 11).
        if isinstance(data.get("support_user_preset"), bool):
            self.state.support_user_preset = data["support_user_preset"]
        _home_flag_raw = data.get("home_flag")
        if isinstance(_home_flag_raw, int):
            _hf = _home_flag_raw & 0xFFFFFFFF if _home_flag_raw < 0 else _home_flag_raw
            self.state.is_support_auto_flow_calibration = bool((_hf >> 15) & 0x1)
            self.state.is_support_pa_calibration = bool((_hf >> 16) & 0x1)
            # BS DeviceManager: ``is_support_user_preset = ((flag >> 22) & 0x1)``
            # — whether the device accepts USER filament presets on AMS slots.
            self.state.support_user_preset = bool((_hf >> 22) & 0x1)
            self._apply_series_calibration_clamps()
            # BS ``parse_home_flag``: ``is_220V_voltage = get_flag_bits(flag, 3)``.
            # Feeds the bed ceiling, which is LOWER at 220 V on the X1 and O
            # series — see ``utils.temperature_limits.bed_limits``.
            self.state.is_220v = bool((_hf >> 3) & 0x1)
            # Bits 0/1/2 — which axes are homed (BS ``DevAxis::IsAxisAtHomeX/Y/Z``).
            #
            # ⚠️ **Zero means all three ARE home.** BS writes each accessor as
            # ``m_home_flag == 0 ? true : (bit)``, so a flag of exactly 0 is the
            # "nothing reported" sentinel and must NOT be read as "nothing
            # homed" — that would refuse a jog on every printer omitting the
            # field. The whole word is the sentinel, not the individual bit.
            if _hf == 0:
                self.state.axis_at_home = {"x": True, "y": True, "z": True}
            else:
                self.state.axis_at_home = {
                    "x": bool(_hf & 0x1),
                    "y": bool((_hf >> 1) & 0x1),
                    "z": bool((_hf >> 2) & 0x1),
                }

        _fun_bits = parse_hex_bitfield(data.get("fun"))
        if _fun_bits is not None:
            self.state.is_support_auto_flow_calibration = bool((_fun_bits >> 6) & 0x1)
            self.state.is_support_pa_calibration = bool((_fun_bits >> 7) & 0x1)
            self.state.is_support_new_auto_cali = bool((_fun_bits >> 40) & 0x1)
            self._apply_series_calibration_clamps()

        # Room left for a timelapse, as the camera reports it. BS keeps these in
        # ``DevStorage`` and never asks for them — ``ipcam_get_media_info`` is a
        # separate question, and this is the number the pre-print warning reads.
        _cam = (data.get("device") or {}).get("cam") if isinstance(data.get("device"), dict) else None
        if isinstance(_cam, dict):
            for _key in ("tl_internal_free_kb", "tl_internal_total_kb", "tl_external_free_kb", "tl_external_total_kb"):
                if isinstance(_cam.get(_key), int) and not isinstance(_cam.get(_key), bool):
                    self.state.timelapse_storage[_key] = _cam[_key]
            # Where the finished recording actually went, absolute, named by the
            # printer itself — ``/userdata/media/timelapse/…`` for internal,
            # ``/media/usb0/timelapse/…`` for the card. Measured on X2D
            # 2026-08-14 across four prints on both media.
            #
            # ⚠️ **Cleared to "" the moment a print starts** and filled once the
            # file is closed, so an empty value means "nothing finished yet",
            # not "no camera". Kept verbatim rather than reduced to a medium:
            # the filename is the half that ends the guessing, since finding a
            # recording by timestamp is what it replaces.
            _path = _cam.get("timelapse_path")
            if isinstance(_path, str):
                self.state.timelapse_path = _path

        # BS ``check_enable_np`` — the print payload carrying all four of ``cfg``,
        # ``fun``, ``aux`` and ``stat``. Gates the per-extruder
        # ``set_extrusion_length`` over the g-code E move.
        #
        # ⚠️ **STICKY, and BS's own is not.** BS re-runs this on every push and
        # lets a sparse message set it back to False, which would make the
        # extruder command flip protocol between one message and the next. Which
        # protocol a machine speaks is a property of its firmware, not of the
        # message that happened to arrive — so once seen it stays, the same
        # reasoning as ``is_nozzle_flow_type_supported`` above.
        if all(k in data for k in ("cfg", "fun", "aux", "stat")):
            self.state.enable_np = True

        # What the heaters will accept, as reported. BS keeps these as parsed
        # vectors and asks their size before trusting them, so a malformed range
        # has to end up indistinguishable from an absent one — hence storing the
        # raw value and letting ``temperature_limits`` do the judging.
        for _field in ("nozzle_temp_range", "bed_temp_range"):
            _raw = data.get(_field)
            if isinstance(_raw, list):
                setattr(self.state, _field, _raw)
        if isinstance(data.get("bed_temperature_limit"), int) and not isinstance(
            data.get("bed_temperature_limit"), bool
        ):
            self.state.bed_temperature_limit = data["bed_temperature_limit"]

        # NOT ported: BS also does
        #   is_support_pa_calibration = jj["support_flow_calibration"]
        # — assigning the **flow** key to the **pa** variable, with no
        # counterpart reading a pa key at all. That reads as a slip in BS rather
        # than a protocol fact, and mirroring it would switch PA support on from
        # a flow flag. Left alone deliberately; revisit if a capture shows the
        # firmware really only sends the flow key.

        # BS's legacy ``flag`` bitfield IS the printer's ``home_flag`` field
        # (BS DeviceManager.cpp:1083 ``m_home_flag = flag``). P1/X1-series
        # printers (e.g. P1S) advertise motor-noise cali support here at BIT 21
        # (BS line 1116: ``is_support_motor_noise_cali = ((flag >> 21) & 0x1)``),
        # NOT via the newer ``fun`` string bit 10 that H2/X2-series use. Parse it
        # so those models expose Motor Noise Cancellation exactly like BS. Runs
        # before the ``fun`` parse below, so ``fun`` wins when a printer sends
        # both (mirrors BS: flag@1116 parsed before fun@4385).
        if isinstance(data.get("home_flag"), int):
            self.state.device_cali_support["support_motor_noise_cali"] = bool((int(data["home_flag"]) >> 21) & 0x1)

        # Device-calibration support flags (Device page → Calibration dialog).
        # Modern firmware sends explicit bool/int fields; only stash the keys the
        # printer actually reported. The API resolver merges these OVER the
        # mirrored per-model config base (hybrid gating; see printer_configs.py).
        for _cali_flag in (
            "support_lidar_calibration",
            "support_ai_monitoring",
            "support_nozzle_offset_calibration",
            "support_high_tempbed_calibration",
            "support_clump_position_calibration",
            "support_motor_noise_cali",
        ):
            if isinstance(data.get(_cali_flag), bool):
                self.state.device_cali_support[_cali_flag] = bool(data[_cali_flag])
        if isinstance(data.get("support_bed_leveling"), int):
            self.state.device_cali_support["support_bed_leveling"] = int(data["support_bed_leveling"])
        # Motor-noise cali support is a LIVE-runtime gate in BS, not a static
        # per-model flag: most models don't send an explicit bool and instead
        # advertise it via the ``fun`` function bitfield, bit 10 — exactly what
        # BS reads (DeviceManager.cpp:4385:
        # ``is_support_motor_noise_cali = get_flag_bits(fun, 10)``, where
        # ``get_flag_bits(str, 10)`` == ``(int(str, 16) >> 10) & 1``). ``fun`` is
        # a hex string (occasionally already an int). Parsed AFTER the explicit
        # bool above so ``fun`` wins when both are present (BS ordering). This
        # applies to every model, so P1S/X2D/etc. now expose it like BS does.
        _fun = data.get("fun")
        if _fun is not None:
            try:
                _fun_int = _fun if isinstance(_fun, int) else int(str(_fun), 16)
                self.state.device_cali_support["support_motor_noise_cali"] = bool((_fun_int >> 10) & 0x1)
                # Safety tab support bits (BS): fun bit 12 = open-door check,
                # bit 62 = idle heating protection.
                self.state.print_options.support_open_door = bool((_fun_int >> 12) & 0x1)
                self.state.print_options.support_idle_heating = bool((_fun_int >> 62) & 0x1)
            except (ValueError, TypeError):
                pass

        # Detect cali completion from ``mc_print_stage`` IDLE flip while a
        # cali session is active. BS DeviceManager.cpp:1003 uses the same
        # heuristic: ``mc_print_stage == 1`` AND ``gcode_file`` contains
        # "auto_cali" → cali finished. We mark status=completed so the wizard
        # frontend can advance from Running to the appropriate Save page.
        if isinstance(data.get("mc_print_stage"), (int, str)):
            try:
                stage_val = int(data["mc_print_stage"])
            except (ValueError, TypeError):
                stage_val = -1
            gcode_file = data.get("gcode_file") or self.state.gcode_file or ""
            if stage_val == 1 and self.state.extrusion_cali_status == "running" and "auto_cali" in str(gcode_file):
                self.state.extrusion_cali_status = "completed"
                # Studio asks for the result when the run ends (``emit_get_PA_calib_results`` /
                # ``emit_get_flow_ratio_calib_results``); the answer fills ``extrusion_cali_results``.
                self._query_auto_cali_result()

        from backend.app.services.print_observation import PrintObservation, run_id

        previous_run_id = getattr(self, "_last_known_run_id", None)
        # Update state fields
        if "gcode_state" in data:
            self.state.state = data["gcode_state"]
        if "gcode_file" in data:
            self.state.gcode_file = data["gcode_file"]
            self.state.current_print = data["gcode_file"]
        if "subtask_name" in data:
            self.state.subtask_name = data["subtask_name"]
            # Prefer subtask_name as current_print if available
            if data["subtask_name"]:
                self.state.current_print = data["subtask_name"]
        if "subtask_id" in data:
            self.state.subtask_id = data["subtask_id"]

        # A start watched from PREPARE/SLICING and not yet RUNNING decides this frame's
        # completion alone, before anything below moves the start window or a latch.
        attempt_frame = self._setup_attempt is not None
        self._setup_attempt_hms_frame = None
        attempt_terminal = self._setup_attempt_frame(data, previous_run_id) if attempt_frame else None

        # Connect-edge print reconciliation — the first full status after each
        # fresh connect. A print that finished while BamDude was stopped or
        # disconnected arrives here with no RUNNING history, so live completion
        # detection cannot fire; the reconcile sweep closes it instead. The flag
        # is a per-client one-shot (so only the FIRST status of this connection
        # fires it) but is re-armed on each new client in carry_print_lifecycle_from,
        # so a later disconnect/reconnect re-runs the sweep (#1542 follow-up).
        if not self._startup_reconcile_done and "gcode_state" in data and "gcode_file" in data and self.on_first_status:
            self._startup_reconcile_done = True
            # subtask_name is the reconcile fallback identity for H2/X-series
            # firmware, whose gcode_file is a generic /data/Metadata/plate_N.gcode.
            self.on_first_status(
                self.state.state,
                self.state.gcode_file or "",
                self.state.subtask_id or "",
                self.state.subtask_name or "",
            )

        # Detect print start (state changes TO RUNNING with a file)
        current_file = (
            self.state.gcode_file
            or self.state.current_print
            or (self._previous_gcode_file if self._inflight_recovery_pending else None)
        )
        is_new_print = (
            self.state.state == "RUNNING"
            # ``_previous_gcode_state is None`` means we haven't seen any
            # prior gcode_state in THIS process lifetime yet — either a fresh
            # BamDude start observing a printer already mid-print (the
            # reporter's #1304 scenario in upstream Bambuddy), or a brand-new
            # client that hasn't yet received its first push. In neither case
            # is this a real IDLE→RUNNING transition. Skipping start-fire here
            # is safe: ``_was_running`` still flips below in its own block, so
            # completion detection isn't affected. Mid-print stale reconnects
            # are unaffected — our reconnect path carries ``_previous_gcode_state``
            # across client recreation, so this guard only fires on genuine
            # process-fresh catch-up.
            and self._previous_gcode_state is not None
            and self._previous_gcode_state != "RUNNING"
            and current_file
            and not self._was_running  # Prevent duplicates when resuming from PAUSE
        )
        # Also detect if file changed while running (new print started)
        is_file_change = (
            self.state.state == "RUNNING"
            and current_file
            and current_file != self._previous_gcode_file
            and bool(self._previous_gcode_file)
        )

        # PREPARE/SLICING are transparent between an observed terminal/idle
        # edge and RUNNING. Do not learn B's id into A's lifecycle meanwhile.
        if self._pending_start_state is None and self._previous_gcode_state in ("IDLE", "FINISH", "FAILED"):
            self._pending_start_state = self._previous_gcode_state
        if self.state.state in ("IDLE", "FINISH", "FAILED"):
            self._pending_start_total = None
            self._pending_start_total_blocked = False
            if self._previous_gcode_state in ("PREPARE", "SLICING"):
                self._pending_start_id = None
            self._pending_start_state = self.state.state
            # Recovery joins exist only while the physical print is in flight.
            # A replacement client must not replay a fenced join after FINISH.
            self._inflight_recovery_pending = False
            self._inflight_recovery_scheduled = False
        packet_run_id = run_id(data.get("subtask_id"))
        if (
            self._pending_start_state
            and packet_run_id
            and packet_run_id != previous_run_id
            # The printer repeats a consumed attempt's terminal with its id until the next
            # print begins: that id is no candidate for the next start.
            and packet_run_id not in self._consumed_attempt_ids
        ):
            if self._pending_start_id is not None and packet_run_id != self._pending_start_id:
                self._pending_start_total = None
            self._pending_start_id = packet_run_id
            if is_printer_status_frame(data):
                self._pending_start_total_blocked = False
        if (
            self._pending_start_state is not None
            and self.state.state in ("PREPARE", "SLICING")
            and is_printer_status_frame(data)
            and packet_run_id
            and packet_run_id == previous_run_id
        ):
            # Later sparse totals still belong to this old-id window until a
            # status frame identifies a new run or terminal/idle ends it.
            self._pending_start_total = None
            self._pending_start_total_blocked = True
        if (
            self._pending_start_state is not None
            and self.state.state in ("PREPARE", "SLICING")
            and is_printer_status_frame(data)
            and "total_layer_num" in data
            and not self._pending_start_total_blocked
        ):
            # Firmware can report the new total before its first RUNNING
            # delta. Remember only a value received in this preparation
            # window, never the cached denominator of the completed print.
            pending_total = int(data["total_layer_num"])
            self._pending_start_total = pending_total if pending_total > 0 else None
        if (
            self._setup_attempt is None
            and self._pending_start_state is not None
            and is_printer_status_frame(data)
            and data.get("gcode_state") in ("PREPARE", "SLICING")
        ):
            # A start watched from its preparation: arm it. The cancel echo of the
            # previous print must not become this attempt's reason.
            self._setup_attempt = SetupAttempt(last_state=data["gcode_state"])
            self._cancel_echo_seen = False
            self._setup_attempt_frame(data, previous_run_id)
        observed_start = bool(self.state.state == "RUNNING" and current_file and self._pending_start_state is not None)
        current_run_id = self._pending_start_id if observed_start else run_id(self.state.subtask_id)
        if self._retired_run_id and current_run_id == self._retired_run_id:
            current_run_id = None
        if observed_start or (self.state.state in ("RUNNING", "PAUSE") and self._retired_run_id):
            self.state.subtask_id = current_run_id
        # While the start window is open only an observed start is a boundary: an id
        # alone (a RUNNING without its file, e.g. the first frame after a reconnect) is not.
        changed_run_id = bool(
            self.state.state == "RUNNING"
            and previous_run_id
            and current_run_id
            and previous_run_id != current_run_id
            and self._pending_start_state is None
        )
        new_print_boundary = observed_start or changed_run_id
        verdict = "same_run"
        if new_print_boundary:
            verdict = "observed_new_start" if observed_start else "different_client_run_id"
            self._run_boundary_generation += 1
            self._last_known_run_id = current_run_id
            self._run_id_unresolved = False
            self._inflight_recovery_pending = False
            self._inflight_recovery_scheduled = False
            self._retired_run_id = previous_run_id if observed_start and not current_run_id else None
        elif is_file_change:
            verdict = "file_change_unproven"
            self._layer_identity_revision += 1
            self._run_id_unresolved = True
        elif (
            not self._run_id_unresolved
            and current_run_id
            and self.state.state in ("RUNNING", "PAUSE")
            # A PAUSE (or a file-less RUNNING) in an open start window belongs to the next
            # print: learning its id here would make it the previous id of its own start.
            and self._pending_start_state is None
        ):
            self._last_known_run_id = current_run_id
            self._retired_run_id = None
        # Whether this boundary saw its print start before any layer (G03 §H0), on this frame's OWN layer:
        # the boundary sets ``state.layer_num`` to 0 before it applies the frame's, and only when the frame
        # has one, so a sparse frame would read as layer 0. The previous print's last layer is no layer of
        # this one -- the same expression the boundary below keeps as ``_stale_layer_num``. A frame with no
        # layer counts only right after a PREPARE / SLICING this connection watched: a reconnect's first
        # frame can be a sparse RUNNING long after the start.
        start_seen = False
        if observed_start:
            if "layer_num" in data:
                try:
                    frame_layer = int(data["layer_num"])
                except (TypeError, ValueError):
                    frame_layer = None
                stale = self.state.layer_num if self.state.layer_num > 1 else 0
                start_seen = frame_layer is not None and (frame_layer <= 1 or bool(stale and frame_layer == stale))
            else:
                start_seen = self._connection_status_state in ("PREPARE", "SLICING")
        observation = PrintObservation(
            verdict,
            previous_run_id,
            current_run_id,
            self._pending_start_state if observed_start else self._previous_gcode_state,
            self._run_boundary_generation,
            self._print_lineage,
            self._layer_identity_revision,
            start_seen=start_seen,
        )
        self._layer_frame_observation = observation
        if observed_start:
            self._pending_start_state = self._pending_start_id = None
            # The start is observed: the ordinary lifecycle takes the attempt over.
            self._setup_attempt = None
            self._consumed_attempt_ids.clear()
        # First PAUSE is as much an in-flight run as RUNNING. Fence detectors
        # before this packet's HMS, including when its filename arrives later.
        if (
            self.state.state in ("RUNNING", "PAUSE")
            and not self._was_running
            and not new_print_boundary
            and self._pending_start_state is None
            and (current_file or self.on_print_running_observed)
        ):
            self._inflight_recovery_pending = True
            if self.on_print_running_observed:
                self._runout_seeded = False
                with self._journal_lock:
                    self._journal_held = True
                    self._journal_generation += 1
            self._was_running = True
            if self.state.timelapse:
                self._timelapse_during_print = True
            self._completion_triggered = False
        running_first_observed = bool(
            self.state.state in ("RUNNING", "PAUSE")
            and self._inflight_recovery_pending
            and not self._inflight_recovery_scheduled
            and current_file
        )
        boundary_layer_edge = None
        if new_print_boundary:
            # Clear the previous print BEFORE applying this frame's counters.
            # The lifecycle reset below must not erase these fresh values.
            # A start we watched is followed, on some firmware, by one frame
            # that repeats the layer the previous print ended on: remember it
            # so it is not read as this print's (see ``_stale_layer_num``).
            # Only above 1 — every print reports layer 1 first, and a one-layer
            # job printed again must keep its own. A run first seen already
            # RUNNING is long past its start frames and is not guarded.
            self._stale_layer_num = self.state.layer_num if observed_start and self.state.layer_num > 1 else 0
            self.state.layer_num = 0
            self.state.total_layers = 0
            self._last_valid_layer_num = 0
            if "total_layer_num" in data:
                new_total = int(data["total_layer_num"])
                if new_total > 0:
                    self.state.total_layers = new_total
            elif observed_start and self._pending_start_total is not None:
                self.state.total_layers = self._pending_start_total
            self._pending_start_total = None
            self._pending_start_total_blocked = False

        if "mc_percent" in data:
            # Save last non-zero progress for usage tracking (firmware resets to 0 on cancel)
            if self.state.progress > 0:
                self._last_valid_progress = self.state.progress
            self.state.progress = float(data["mc_percent"])
        if "mc_remaining_time" in data:
            self.state.remaining_time = int(data["mc_remaining_time"])
        if "mc_print_sub_stage" in data:
            new_sub_stage = int(data["mc_print_sub_stage"])
            if new_sub_stage != self.state.mc_print_sub_stage:
                logger.debug(
                    f"[{self.serial_number}] mc_print_sub_stage changed: "
                    f"{self.state.mc_print_sub_stage} -> {new_sub_stage}"
                )
            self.state.mc_print_sub_stage = new_sub_stage
        if "layer_num" in data:
            new_layer = int(data["layer_num"])
            if self._stale_layer_num and new_layer == self._stale_layer_num:
                logger.debug(
                    "[%s] ignoring layer_num %s: the last layer of the previous print",
                    self.serial_number,
                    new_layer,
                )
                new_layer = self.state.layer_num
            elif new_layer > 0:
                # The new print reports a layer of its own; from here on the
                # previous print's value is a layer this print can reach.
                self._stale_layer_num = 0
            old_layer = self.state.layer_num
            # Save last non-zero layer for usage tracking (firmware resets to 0 on cancel)
            if old_layer > 0:
                self._last_valid_layer_num = old_layer
            self.state.layer_num = new_layer
            # Trigger layer change callback if layer increased. Both edges are
            # reported: a "fire at layer N" consumer needs to know whether the
            # print crossed N, and dropped reports mean it can jump over it.
            if new_layer > old_layer and self.on_layer_change:
                if new_print_boundary and (observed_start or not is_file_change):
                    boundary_layer_edge = (new_layer, old_layer)
                elif not is_file_change:
                    self.on_layer_change(new_layer, old_layer)
                # A file-change-only boundary may still have the old print's
                # timelapse/macro memory. Its next edge uses this fresh layer.
            # Finish-photo on the last-layer edge (#1867). On models that skip the
            # stg_cur=22 stage (e.g. A1 Mini) the stage-22 trigger below never fires and
            # the FINISH fallback only lands after the user's End G-code has run (parked /
            # swapped / cleared plate). Catching the crossing into the final layer captures
            # the real print while it's still on the bed. One-shot via _finish_photo_captured
            # so the stage-22 / FINISH paths become no-ops for this print.
            total_for_finish = self.state.total_layers or 0
            if (
                not new_print_boundary
                # An armed setup attempt takes its photo only at its own FINISH.
                and not attempt_frame
                and self._setup_attempt is None
                and total_for_finish > 0
                and new_layer >= total_for_finish
                and old_layer < total_for_finish
                and self._was_running
                and not self._finish_photo_captured
                and self.on_finish_photo_moment
            ):
                self._finish_photo_captured = True
                logger.info(
                    "[%s] FINISH PHOTO MOMENT (last-layer) — layer=%s/%s, timelapse_active=%s",
                    self.serial_number,
                    new_layer,
                    total_for_finish,
                    self._timelapse_during_print,
                )
                self.on_finish_photo_moment(
                    {
                        "trigger": "last_layer",
                        "filename": self._previous_gcode_file or self.state.gcode_file,
                        "subtask_name": self.state.subtask_name,
                        "subtask_id": self.state.subtask_id,
                        "timelapse_was_active": self._timelapse_during_print,
                    }
                )
        if not new_print_boundary and "total_layer_num" in data:
            # Keep layer-before-total ordering on ordinary/catch-up frames.
            # Guard against the firmware's end-of-print total_layer_num=0 push clobbering the
            # cached total — a zeroed total zeroed the linear-usage denominator and credited
            # every gram of an AMS-Backup mid-print spool swap to the 2nd spool (#1771).
            new_total = int(data["total_layer_num"])
            if new_total > 0:
                self.state.total_layers = new_total

        # Log fan fields once for debugging
        if not hasattr(self, "_fan_fields_logged"):
            fan_fields = {k: v for k, v in data.items() if "fan" in k.lower()}
            if fan_fields:
                logger.debug("[%s] Fan fields in MQTT data: %s", self.serial_number, fan_fields)
                self._fan_fields_logged = True

        # ⚠️ The scale is decided by WHICH FIELD the number came from, never by
        # how big it is. BS ``DevFan::ParseV1_0`` has two branches and prefers
        # the packed one; ours guessed instead, with ``if speed <= 15`` — so a
        # genuine 10 out of 255 (4 %) was read as gear 10 and shown as 67 %.
        # A magnitude cannot say what scale it is in; its source can.
        _gear_fields = ("cooling_fan_speed", "big_fan1_speed", "big_fan2_speed", "heatbreak_fan_speed")
        if "fan_gear" in data:
            packed = _fan_gear_bytes(data["fan_gear"])
            if packed is not None:
                cooling, aux, chamber = packed
                self.state.cooling_fan_speed = _percent_from_byte(cooling)
                self.state.big_fan1_speed = _percent_from_byte(aux)
                self.state.big_fan2_speed = _percent_from_byte(chamber)
        else:
            for field in _gear_fields:
                if field in data:
                    setattr(self.state, field, self._percent_from_gear(data[field]))

        # Calibration stage tracking
        if "stg_cur" in data:
            new_stg = data["stg_cur"]
            # #1721: capture the stage we're transitioning FROM and the raw
            # incoming stage before the macro-tracking branch below can null
            # `new_stg` out — the finish-photo edge detector needs both.
            prev_stg_for_finish_photo = self.state.stg_cur
            incoming_stg_for_finish_photo = data["stg_cur"]
            if new_stg != self.state.stg_cur:
                logger.debug(
                    "[%s] stg_cur: %s (%s) -> %s (%s)",
                    self.serial_number,
                    self.state.stg_cur,
                    get_stage_name(self.state.stg_cur),
                    new_stg,
                    get_stage_name(new_stg),
                )
                # ⚠️ A stage we CANNOT name is the one worth seeing at the
                # default log level. STAGE_NAMES is hand-maintained and every
                # new model adds to it, so a printer occasionally reports a
                # number that is not in it and the card reads "Unknown stage
                # (72)" — with nothing behind it to say when that happened or
                # what the printer was doing, because the DEBUG line above is
                # off in normal running and by the time anyone looks the
                # printer has moved on.
                #
                # Recorded once per stage number per session, with the model,
                # the stage it came from and the print state — which is what
                # naming it afterwards needs. A normal print logs nothing new.
                if (
                    isinstance(new_stg, int)
                    and not isinstance(new_stg, bool)
                    # ⚠️ -1 and 255 are OUR OWN "not in a stage" sentinels (and
                    # -1 is the field's initial value), not something the
                    # firmware reports. Every print would otherwise report one
                    # on the way out of its last real stage.
                    and new_stg not in (-1, 255)
                    and new_stg not in STAGE_NAMES
                    and new_stg not in self._unnamed_stages_seen
                ):
                    self._unnamed_stages_seen.add(new_stg)
                    logger.info(
                        "[%s] Unnamed print stage %s on model %s, entered from %s (%s); "
                        "state=%s progress=%s%% layer=%s/%s",
                        self.serial_number,
                        new_stg,
                        self.model,
                        self.state.stg_cur,
                        get_stage_name(self.state.stg_cur),
                        self.state.state,
                        self.state.progress,
                        self.state.layer_num,
                        self.state.total_layers,
                    )

            # Macro execution tracking via stg_cur transitions
            # Start marker: stg_cur becomes 0 ("Printing") via claim_action:0
            # End marker: stg_cur becomes -1 or 255 (idle) via claim_action:{idle_stg}
            if self.state.macro_executing:
                if self.state.stg_cur != 0 and new_stg == 0:
                    # Macro started executing - push state to frontend
                    logger.info(
                        "[%s][MACRO] Execution started - stg_cur %s->0, macro='%s'",
                        self.serial_number,
                        self.state.stg_cur,
                        self.state.macro_executing,
                    )
                    self.state.stg_cur = new_stg
                    if self.on_state_change:
                        self.on_state_change(self.state)
                elif self.state.stg_cur == 0 and new_stg != 0:
                    # Macro completed - stg_cur left 0 (goes to -1 or 255 = idle)
                    macro_name = self.state.macro_executing
                    self.state.macro_executing = None
                    self.state.stg_cur = new_stg
                    logger.info(
                        "[%s][MACRO] Execution completed - stg_cur 0->%s, macro='%s'",
                        self.serial_number,
                        new_stg,
                        macro_name,
                    )
                    if self.on_macro_complete:
                        self.on_macro_complete(macro_name, "completed")
                    if self.on_state_change:
                        self.on_state_change(self.state)
                    # Skip normal stg_cur assignment below - already set
                    new_stg = None

            if new_stg is not None:
                self.state.stg_cur = new_stg

            # #1721 end-of-print finish photo trigger.
            # Stage 22 = "Filament unloading" fires at end-of-print AND
            # during mid-print color swaps. The end-of-print gate
            # (progress>=99 / layer>=total / remaining<=0) disambiguates
            # — those signals only line up at the real end. Edge-only
            # (prev != 22) so the trigger fires once per stage entry.
            if (
                not new_print_boundary
                and not attempt_frame
                and self._setup_attempt is None
                and incoming_stg_for_finish_photo == 22
                and prev_stg_for_finish_photo != 22
                and self._was_running
                and not self._finish_photo_captured
                and self.on_finish_photo_moment
            ):
                progress = self.state.progress or 0.0
                layer_num = self.state.layer_num or 0
                total_layers = self.state.total_layers or 0
                remaining = self.state.remaining_time or 0
                is_end_of_print = progress >= 99 or (total_layers > 0 and layer_num >= total_layers) or remaining <= 0
                if is_end_of_print:
                    self._finish_photo_captured = True
                    logger.info(
                        "[%s] FINISH PHOTO MOMENT (stage-22) — progress=%s, layer=%s/%s, "
                        "remaining=%smin, timelapse_active=%s",
                        self.serial_number,
                        progress,
                        layer_num,
                        total_layers,
                        remaining,
                        self._timelapse_during_print,
                    )
                    self.on_finish_photo_moment(
                        {
                            "trigger": "stage_22",
                            "filename": self._previous_gcode_file or self.state.gcode_file,
                            "subtask_name": self.state.subtask_name,
                            "subtask_id": self.state.subtask_id,
                            "timelapse_was_active": self._timelapse_during_print,
                        }
                    )
        if "stg" in data:
            self.state.stg = data["stg"] if isinstance(data["stg"], list) else []

        # Temperature data
        temps = {}
        # Log all fields for debugging dual-nozzle temperature discovery (only once)
        if "bed_temper" in data and not hasattr(self, "_temp_fields_logged"):
            temp_fields = {k: v for k, v in data.items() if "temp" in k.lower() or "chamber" in k.lower()}
            logger.debug("[%s] Temperature-related fields: %s", self.serial_number, temp_fields)
            # Log ALL keys in print data for H2D temperature discovery
            all_keys = sorted(data.keys())
            logger.debug("[%s] ALL print data keys (%s): %s", self.serial_number, len(all_keys), all_keys)
            self._temp_fields_logged = True

        # Log vir_slot data (once) - this may contain per-extruder slot mapping for H2D
        if "vir_slot" in data and not hasattr(self, "_vir_slot_logged"):
            logger.debug("[%s] vir_slot data: %s", self.serial_number, data["vir_slot"])
            self._vir_slot_logged = True

        # Log nozzle hardware info fields (once)
        nozzle_fields = {
            k: v
            for k, v in data.items()
            if "nozzle" in k.lower() or "hw" in k.lower() or "extruder" in k.lower() or "upgrade" in k.lower()
        }
        if nozzle_fields and not hasattr(self, "_nozzle_fields_logged"):
            logger.debug("[%s] Nozzle/hardware fields in MQTT data: %s", self.serial_number, nozzle_fields)
            self._nozzle_fields_logged = True
        # Parse active extruder from device.extruder.state bit 8
        # bit 8 = 0 → RIGHT extruder (active_extruder=0)
        # bit 8 = 1 → LEFT extruder (active_extruder=1)
        if "device" in data and isinstance(data.get("device"), dict):
            device = data["device"]
            # One-shot identification probe: surface whatever the firmware uses to
            # name itself so an unknown model in a support bundle becomes self-
            # diagnosing (A2L #1684 surfaced this — get_version had disconnected).
            # INFO level so it lands in support bundles without debug. Falls back
            # to device.keys() if none of the known fields are present (so a
            # future Bambu rename like `model_name` is still observable).
            if not getattr(self, "_device_id_logged", False):
                id_fields = {
                    k: device.get(k)
                    for k in ("dev_model_name", "dev_product_name", "dev_id", "project_name")
                    if k in device
                }
                if id_fields:
                    logger.info("[%s] Device identification: %s", self.serial_number, id_fields)
                else:
                    logger.info(
                        "[%s] Device identification: no known id fields; device.keys=%s",
                        self.serial_number,
                        sorted(device.keys()),
                    )
                self._device_id_logged = True
            if "extruder" in device and "state" in device["extruder"]:
                # Already read once before this frame's AMS block (``_parse_extruder_position``).
                self._store_active_extruder(device["extruder"]["state"])

        # Log device.extruder structure for active extruder
        if "device" in data and isinstance(data.get("device"), dict):
            device = data["device"]
            if "extruder" in device:
                ext_data = device["extruder"]
                # Log 'state' field - OrcaSlicer uses bits 12-14 for switch state
                if "state" in ext_data and isinstance(ext_data["state"], int):
                    state_val = ext_data["state"]
                    # Extract bits 12-14 (3 bits) for switch state
                    switch_state = (state_val >> 12) & 0x7
                    logger.debug(
                        f"[{self.serial_number}] device.extruder.state={state_val} (switch_state bits 12-14: {switch_state})"
                    )
                # Log 'cur' field if present (might indicate current/active extruder)
                if "cur" in ext_data:
                    logger.debug("[%s] device.extruder.cur: %s", self.serial_number, ext_data["cur"])

        # FTS: BS treats aux bit 29 as the installation authority.  A sparse
        # ``fila_switch`` object is a legacy-positive fallback only; it cannot
        # undo a same-generation explicit aux=false.  Arrays are sparse deltas,
        # and their members are packed AMS/slot values, not global tray ids.
        device = data.get("device") if isinstance(data.get("device"), dict) else {}
        fs_data = device.get("fila_switch") if isinstance(device, dict) else None
        aux = parse_hex_bitfield(data.get("aux")) if "aux" in data else None
        fs = self.state.fila_switch
        if aux is not None:
            installed = bool((aux >> 29) & 1)
            self.state.fts_pending_confirmation = False
            if not installed:
                self.state.fila_switch = FilaSwitchState(authoritative=True)
                fs = self.state.fila_switch
            else:
                fs.installed = True
                fs.authoritative = True
        elif isinstance(fs_data, dict) and not fs.authoritative:
            fs.installed = True
            self.state.fts_pending_confirmation = False

        if fs.installed and isinstance(fs_data, dict):
            in_raw = fs_data.get("in")
            if isinstance(in_raw, list) and len(in_raw) == 2:
                fs.in_slots = [_fts_global_slot(value) for value in in_raw]
            out_raw = fs_data.get("out")
            if isinstance(out_raw, list) and len(out_raw) == 2:
                fs.out_extruders = [_fts_out_extruder(value) for value in out_raw]
            if "stat" in fs_data:
                fs.stat = _fts_int(fs_data["stat"], fs.stat)
            if "info" in fs_data:
                fs.info = _fts_int(fs_data["info"], fs.info)

        if "bed_temper" in data:
            temps["bed"] = float(data["bed_temper"])
        if "bed_target_temper" in data:
            temps["bed_target"] = float(data["bed_target_temper"])
        self._parse_extruder_slots(data)
        # A direct-connected rack (H3C, P3C) is one toolhead: its temperature is
        # ``device.extruder.info[0].temp`` (Studio ``ParseV2_0``) and the flat
        # ``nozzle_temper`` / ``nozzle_target_temper`` are not read at all —
        # after a swap they still report the hotend just put back in the rack
        # (upstream f71e29f87, seen on hardware).
        direct_rack = self.direct_rack
        # Check if this is H2D (has device.extruder.info with 2 extruders)
        has_h2d_extruder_info = (
            not direct_rack
            and "device" in data
            and isinstance(data.get("device"), dict)
            and "extruder" in data["device"]
            and isinstance(data["device"]["extruder"].get("info"), list)
            and len(data["device"]["extruder"]["info"]) >= 2
        )

        # Standard nozzle fields: these are for the RIGHT/default nozzle on H2D
        # For H2D, we use these for nozzle_2 (RIGHT), for others use as nozzle (primary)
        # NOTE: On H2D, nozzle_temper seems to mirror left nozzle - we override with extruder_info[0] later
        if "nozzle_temper" in data and not direct_rack:
            if has_h2d_extruder_info:
                temps["nozzle_2"] = float(data["nozzle_temper"])  # Will be overridden by extruder_info[0]
            else:
                temps["nozzle"] = float(data["nozzle_temper"])
        if "nozzle_target_temper" in data and not direct_rack:
            if has_h2d_extruder_info:
                temps["nozzle_2_target"] = float(data["nozzle_target_temper"])  # RIGHT target on H2D
            else:
                temps["nozzle_target"] = float(data["nozzle_target_temper"])
        # Second nozzle for dual-extruder printers - skip for H2D (uses device.extruder.info instead)
        if not has_h2d_extruder_info and not direct_rack:
            # Try multiple possible field names used by different firmware versions
            if "nozzle_temper_2" in data:
                val = float(data["nozzle_temper_2"])
                if -50 < val < 500:  # Valid temp range
                    temps["nozzle_2"] = val
                else:
                    logger.debug("[%s] nozzle_temper_2=%s out of range", self.serial_number, val)
            elif "right_nozzle_temper" in data:
                val = float(data["right_nozzle_temper"])
                if -50 < val < 500:  # Valid temp range
                    temps["nozzle_2"] = val
                else:
                    logger.debug("[%s] right_nozzle_temper=%s out of range", self.serial_number, val)
            if "nozzle_target_temper_2" in data:
                val = float(data["nozzle_target_temper_2"])
                if 0 <= val < 500:  # Valid temp range
                    temps["nozzle_2_target"] = val
                else:
                    logger.debug("[%s] nozzle_target_temper_2=%s out of range", self.serial_number, val)
            elif "right_nozzle_target_temper" in data:
                val = float(data["right_nozzle_target_temper"])
                if 0 <= val < 500:  # Valid temp range
                    temps["nozzle_2_target"] = val
                else:
                    logger.debug("[%s] right_nozzle_target_temper=%s out of range", self.serial_number, val)
            # Also check for left nozzle as primary (some H2 models)
            if "left_nozzle_temper" in data and "nozzle" not in temps:
                temps["nozzle"] = float(data["left_nozzle_temper"])
            if "left_nozzle_target_temper" in data and "nozzle_target" not in temps:
                temps["nozzle_target"] = float(data["left_nozzle_target_temper"])
        if "chamber_temper" in data:
            chamber_val = float(data["chamber_temper"])
            logger.debug("[%s] chamber_temper raw value: %s", self.serial_number, chamber_val)
            # Check if we recently set the target locally (within 5 seconds)
            local_set_time = self.state.temperatures.get("_chamber_target_set_time", 0)
            respect_local = (time.time() - local_set_time) < 5.0
            # H2D protocol: chamber_temper encoding indicates heater state
            # - When > 500: encoded as (target * 65536 + current) - heater is ON
            # - When < 500: direct Celsius current temp only - heater is OFF
            if -50 < chamber_val < 100:
                # Direct value = the CURRENT temperature. It says nothing about
                # the target — BS reads that from the separate top-level ``ctt``
                # (``DevChamber::ParseChamberV1_0``), handled below.
                temps["chamber"] = chamber_val
                if not respect_local and "ctt" not in data:
                    # ⚠️ Asserting 0 here was an inference BS does not make: a
                    # machine soaking at 50 °C renders as target 0, and the
                    # history chart draws a flat zero under a rising curve. Kept
                    # only for firmware that sends neither ``ctt`` nor
                    # ``device.ctc`` — there it is the old behaviour, no worse.
                    temps["chamber_target"] = 0.0
                    logger.debug("[%s] chamber_temper direct value: %s°C, no ctt", self.serial_number, chamber_val)
            else:
                logger.debug("[%s] chamber_temper %s out of direct range", self.serial_number, chamber_val)
                # Try to decode if it looks like an encoded value
                if chamber_val > 500:
                    mqtt_target = int(chamber_val) // 65536
                    current = int(chamber_val) % 65536
                    logger.debug(
                        f"[{self.serial_number}] chamber_temper decoded: mqtt_target={mqtt_target}, current={current}, respect_local={respect_local}"
                    )
                    if -50 < current < 100:
                        temps["chamber"] = float(current)
                    # Store decoded target for later use, but DON'T set chamber_heating here!
                    # Heating state will be calculated later after parsing ctc.info.target (explicit target)
                    # which is the authoritative source the slicer uses.
                    if not respect_local:
                        if 0 <= mqtt_target <= 60:
                            # Store as "decoded" target - may be overridden by explicit target fields
                            temps["_chamber_decoded_target"] = float(mqtt_target)
        # Top-level ``ctt`` — the chamber TARGET on the V1 protocol. BS
        # ``DevChamber::ParseChamberV1_0`` reads exactly two fields:
        #
        #     chamber_temper -> current
        #     ctt            -> target
        #
        # ⚠️ We read the first and not the second, and inferred the target from
        # the shape of the first instead. That inference has no counterpart in
        # BS, and it is the reason a machine soaking at 50 °C could render with
        # a target of 0. It also matters for the preheat stage, which waits on
        # this number.
        if "ctt" in data and not respect_local:
            try:
                _ctt = float(data["ctt"])
            except (TypeError, ValueError):
                _ctt = None
            if _ctt is not None and 0 <= _ctt <= 100:
                temps["chamber_target"] = _ctt

        # Chamber target temperature (set by print file or display)
        if "mc_target_cham" in data:
            mc_target = float(data["mc_target_cham"])
            logger.debug("[%s] mc_target_cham raw value: %s", self.serial_number, mc_target)
            # Filter out encoded/invalid values - valid chamber target is 0-60°C
            if 0 <= mc_target <= 60:
                temps["chamber_target"] = mc_target
        # H2D series: Chamber temp is in info.temp (may be encoded or direct °C)
        # NOTE: Don't set chamber_heating here - let ctc.info.target or fallback logic handle it
        # The encoded target in info.temp may be stale (slicer uses ctc.info.target as source of truth)
        try:
            if "info" in data and isinstance(data["info"], dict):
                info_temp = data["info"].get("temp")
                if info_temp is not None and "chamber" not in temps:
                    # Check for encoded value (target * 65536 + current)
                    if info_temp > 500:
                        # Decode: extract current temperature and target
                        target = info_temp // 65536
                        current = info_temp % 65536
                        temps["chamber"] = float(current)
                        # Store decoded target as fallback (may be overridden by ctc.info.target)
                        if "_chamber_decoded_target" not in temps:
                            temps["_chamber_decoded_target"] = float(target)
                        logger.debug(
                            f"[{self.serial_number}] info.temp encoded: {info_temp} -> current={current}, decoded_target={target}"
                        )
                    elif -50 < info_temp < 100:
                        # Valid direct temperature - heater is OFF
                        temps["chamber"] = float(info_temp)
                        temps["chamber_target"] = 0.0  # Direct value means heater off
                        logger.debug("[%s] info.temp direct: %s°C (heater OFF)", self.serial_number, info_temp)
            # H2D series: Dual extruder temps are in device.extruder.info array
            # Temperature values are encoded as fixed-point (value / 65536 = °C)
            if "device" in data and isinstance(data["device"], dict):
                device = data["device"]
                # Parse dual extruder temperatures
                extruder_data = device.get("extruder", {})
                extruder_info = extruder_data.get("info", [])
                if direct_rack and isinstance(extruder_info, list) and extruder_info:
                    self._apply_toolhead_temp(extruder_info[0], temps)
                elif isinstance(extruder_info, list) and len(extruder_info) >= 1:
                    # H2D nozzle mapping: id=0 is RIGHT nozzle (default), id=1 is LEFT nozzle
                    # Only parse dual nozzle temps if this is actually a dual nozzle printer (H2D)
                    # has_h2d_extruder_info requires len(extruder_info) >= 2
                    if has_h2d_extruder_info:
                        # Right nozzle (extruder 0) - use extruder_info for actual temp, not nozzle_temper
                        # nozzle_temper field seems to mirror left nozzle on H2D, so use extruder_info[0]
                        if "temp" in extruder_info[0]:
                            temp_val = extruder_info[0]["temp"]
                            if temp_val > 500:
                                # Encoded format: temp = target * 65536 + current
                                target = temp_val // 65536
                                current = temp_val % 65536
                                if -50 < current < 500:
                                    temps["nozzle_2"] = float(current)
                                if 0 < target < 500:
                                    temps["nozzle_2_target"] = float(target)
                                temps["nozzle_2_heating"] = target > 0 and current < target
                            elif -50 < temp_val < 500:
                                # Direct Celsius value = heater is OFF
                                temps["nozzle_2"] = float(temp_val)
                                temps["nozzle_2_target"] = 0.0
                                temps["nozzle_2_heating"] = False
                    # Left nozzle (extruder 1) - only for dual nozzle printers
                    # H2D protocol: temp field encoding depends on value
                    # - When > 500: encoded as (target * 65536 + current) - heater is ON
                    # - When < 500: direct Celsius current temp only - heater is OFF
                    if len(extruder_info) >= 2 and "temp" in extruder_info[1]:
                        ext1 = extruder_info[1]
                        temp_val = ext1["temp"]

                        # Check if we recently set the target locally (within 5 seconds)
                        # If so, don't let MQTT data overwrite it
                        local_set_time = self.state.temperatures.get("_nozzle_target_set_time", 0)
                        respect_local_target = (time.time() - local_set_time) < 5.0

                        if temp_val > 500:
                            # Encoded format: temp = target * 65536 + current
                            target = temp_val // 65536
                            current = temp_val % 65536
                            if 0 < target < 500 and not respect_local_target:
                                temps["nozzle_target"] = float(target)
                            if -50 < current < 500:
                                temps["nozzle"] = float(current)
                            # Heating = encoded AND we're using the MQTT target (not local override)
                            # If local target is being respected, use local target to determine heating
                            if respect_local_target:
                                local_target = self.state.temperatures.get("nozzle_target", 0)
                                temps["nozzle_heating"] = local_target > 0 and current < local_target
                            else:
                                temps["nozzle_heating"] = target > 0 and current < target
                        elif -50 < temp_val < 500:
                            # Direct Celsius = heater is OFF (or at target with heater off)
                            temps["nozzle"] = float(temp_val)
                            if not respect_local_target:
                                temps["nozzle_target"] = 0.0
                            temps["nozzle_heating"] = False  # Direct = not heating
                    # Parse H2D snow field (slot now) for accurate tray_now disambiguation
                    # snow encodes AMS ID in high byte: ams_id = snow >> 8, slot = snow & 0xFF
                    if has_h2d_extruder_info:
                        # Already read once before this frame's AMS block (``_parse_extruder_position``).
                        self._store_extruder_snow(extruder_info)
                # Parse bed heating state from device.bed.info.temp encoding
                # temp > 500 means encoded (target*65536+current), heating = target > 0 AND current < target
                bed_data = device.get("bed", {})
                bed_info = bed_data.get("info", {})
                if "temp" in bed_info:
                    temp_val = bed_info["temp"]
                    if temp_val > 500:
                        target = temp_val // 65536
                        current = temp_val % 65536
                        temps["bed_heating"] = target > 0 and current < target
                    else:
                        temps["bed_heating"] = False
                # Parse chamber temp from device.ctc.info.temp if not already set
                ctc_data = device.get("ctc", {})
                ctc_info = ctc_data.get("info", {})
                # Parse airduct mode (0=cooling, 1=heating) + parts + modes
                airduct_data = device.get("airduct", {})
                if "modeCur" in airduct_data:
                    new_mode = airduct_data["modeCur"]
                    # A push sent before our command reached the printer still
                    # describes the old mode; inside the hold it is stale news.
                    _hold = self.state.printer_settings_hold.get("airduct_mode")
                    if _hold is not None and (time.time() - _hold) < 3.0:
                        pass
                    else:
                        if new_mode != self.state.airduct_mode:
                            logger.debug(
                                f"[{self.serial_number}] airduct_mode changed: {self.state.airduct_mode} -> {new_mode}"
                            )
                        self.state.airduct_mode = new_mode
                self._parse_airduct_parts(airduct_data)
                # Parse chamber temp - may be encoded as (target*65536+current) when > 500
                # Check if we recently set the target locally (within 5 seconds)
                local_set_time = self.state.temperatures.get("_chamber_target_set_time", 0)
                respect_local_target = (time.time() - local_set_time) < 5.0

                # Log ctc_info contents for debugging
                if ctc_info:
                    logger.debug("[%s] ctc_info keys: %s", self.serial_number, list(ctc_info.keys()))

                # FIRST: Parse explicit ctc.info.target if available - this is the authoritative target
                # (what the slicer shows). This OVERRIDES any previously decoded target.
                explicit_target = None
                if "target" in ctc_info:
                    target_val = ctc_info["target"]
                    logger.debug(
                        f"[{self.serial_number}] ctc_info.target explicit value: {target_val}, respect_local={respect_local_target}"
                    )
                    # Filter out invalid values (valid chamber target is 0-60°C)
                    if 0 <= target_val <= 60 and not respect_local_target:
                        explicit_target = float(target_val)
                        temps["chamber_target"] = explicit_target  # Override any previous value
                        logger.debug(
                            f"[{self.serial_number}] Setting chamber_target from ctc_info.target: {explicit_target}"
                        )

                # Parse chamber temp from ctc.info.temp - may be encoded
                if "temp" in ctc_info and "chamber" not in temps:
                    temp_val = ctc_info["temp"]
                    logger.debug("[%s] ctc_info.temp raw value: %s", self.serial_number, temp_val)
                    if temp_val > 500:
                        # Encoded value: decode target and current
                        decoded_target = temp_val // 65536
                        current = temp_val % 65536
                        temps["chamber"] = float(current)
                        logger.debug(
                            f"[{self.serial_number}] ctc_info.temp decoded: target={decoded_target}, current={current}, explicit_target={explicit_target}"
                        )

                        # Determine which target to use for heating state:
                        # Priority: local target > explicit target > decoded target
                        if respect_local_target:
                            local_target = self.state.temperatures.get("chamber_target", 0)
                            temps["chamber_heating"] = local_target > 0 and current < local_target
                        elif explicit_target is not None:
                            # Use explicit ctc.info.target - this is what slicer sees
                            temps["chamber_heating"] = explicit_target > 0 and current < explicit_target
                        else:
                            # Fallback to decoded target only if no explicit target available
                            if not respect_local_target and "chamber_target" not in temps:
                                temps["chamber_target"] = float(decoded_target)
                            temps["chamber_heating"] = decoded_target > 0 and current < decoded_target
                    else:
                        # Direct value (not encoded) - heater is OFF
                        temps["chamber"] = float(temp_val)
                        temps["chamber_heating"] = False
        except Exception as e:
            logger.warning("[%s] Error parsing H2D temperatures: %s", self.serial_number, e)
        if temps:
            # Handle chamber_target: prefer explicit over decoded
            if "_chamber_decoded_target" in temps and "chamber_target" not in temps:
                # No explicit target available, use decoded target from chamber_temper
                temps["chamber_target"] = temps["_chamber_decoded_target"]
            # Remove internal temp key before merging
            temps.pop("_chamber_decoded_target", None)

            # Merge new temps into existing, preserving valid values when new ones are filtered out
            for key, value in temps.items():
                self.state.temperatures[key] = value

            # Calculate chamber_heating after all targets are known
            # Priority: local target (if recent) > explicit target (chamber_target) > 0
            if "chamber" in temps and "chamber_heating" not in temps:
                current = self.state.temperatures.get("chamber", 0)
                local_set_time = self.state.temperatures.get("_chamber_target_set_time", 0)
                respect_local = (time.time() - local_set_time) < 5.0

                if respect_local:
                    # Use locally-set target
                    target = self.state.temperatures.get("chamber_target", 0)
                else:
                    # Use explicit/decoded target from MQTT
                    target = self.state.temperatures.get("chamber_target", 0)

                self.state.temperatures["chamber_heating"] = target > 0 and current < target
                logger.debug(
                    f"[{self.serial_number}] Chamber heating calculated: target={target}, current={current}, heating={self.state.temperatures['chamber_heating']}, respect_local={respect_local}"
                )

            # Debug: log chamber value if it was updated
            if "chamber" in temps:
                logger.debug(
                    f"[{self.serial_number}] Chamber temp updated to: {self.state.temperatures.get('chamber')}, target: {self.state.temperatures.get('chamber_target')}, heating: {self.state.temperatures.get('chamber_heating')}"
                )

            # Calculate nozzle_heating for single nozzle printers (not set by H2D parsing)
            # For H2D, nozzle_heating is set in temps dict; for single nozzle, calculate here
            if "nozzle" in temps and "nozzle_heating" not in temps:
                current = self.state.temperatures.get("nozzle", 0)
                target = self.state.temperatures.get("nozzle_target", 0)
                self.state.temperatures["nozzle_heating"] = target > 0 and current < target

            # Calculate bed_heating for non-H2 printers (H2 sets it from device.bed.info.temp above;
            # standard printers only report bed_temper/bed_target_temper, so mirror the nozzle fallback).
            if "bed" in temps and "bed_heating" not in temps:
                current = self.state.temperatures.get("bed", 0)
                target = self.state.temperatures.get("bed_target", 0)
                self.state.temperatures["bed_heating"] = target > 0 and current < target

        if new_print_boundary:
            # Drop the previous run's local projection before the current frame
            # is parsed. Only its own reports prove what the firmware cleared.
            self.state.hms_errors = []
            self.state.hms_array_reported = False
            self.state.hms_scalar_reported = False
            # A new print skips nothing until the printer says so. A P1S sends ``s_obj`` only in a full
            # status, so the last print's list would stay (upstream #3980). This is the one place that
            # empties it: loading a print's objects never does.
            self.state.skipped_objects = []

        # Parse HMS (Health Management System) errors
        if "hms" in data:
            hms_list = data["hms"]
            logger.debug("[%s] HMS data received: %s", self.serial_number, hms_list)
            self.state.hms_errors = []
            self.state.hms_array_reported = isinstance(hms_list, list)
            # An array rebuild drops the cached scalar. Only a register report
            # can establish whether the printer really cleared that fault.
            self.state.hms_scalar_reported = False
            # Reconciled against the whole list once it is rebuilt, below: a
            # verdict on "is the printer refusing our commands" has to be drawn
            # from the absence of the code as much as from its presence.
            verify_failed = False
            if isinstance(hms_list, list):
                for hms in hms_list:
                    if isinstance(hms, dict):
                        # HMS format: {"attr": attribute_code, "code": error_code}
                        # attr contains module/severity info, code contains error number
                        # Both are needed to construct the wiki URL
                        attr = hms.get("attr", 0)
                        code = hms.get("code", 0)
                        if isinstance(attr, str):
                            attr = int(attr.replace("0x", ""), 16) if attr else 0
                        if isinstance(code, str):
                            code = int(code.replace("0x", ""), 16) if code else 0
                        # Severity comes from ``code``, not from ``attr``.
                        # BS ``DevHMSItem::parse`` (DeviceCore/DevHMS.cpp):
                        #
                        #     m_module_num  = (attr >> 16) & 0xFF
                        #     m_part_id     = (attr >> 8)  & 0xFF
                        #     msg_level_int = code >> 16
                        #
                        # This read ``(attr >> 8) & 0xF`` — BS's **part id**, a
                        # different field entirely — so every fault was ranked
                        # by which component reported it. On a wall of printers
                        # the severity pip IS the triage signal, and it was
                        # pointing at noise.
                        severity = _hms_severity_from_code(code)
                        # Module is in attr byte 3 (bits 24-31)
                        module = (attr >> 24) & 0xFF
                        # Skip non-error status codes - all real HMS errors
                        # have code >= 0x4000. Lower values are status/phase
                        # indicators that some firmware sends during normal printing.
                        if code < 0x4000:
                            continue
                        # Skip user-action echoes — the printer firmware emits these
                        # as part of normal user-cancel sequences. They're not faults
                        # and shouldn't count toward "X problem" badges or surface as
                        # red pips on the printer card. Backend's notification path
                        # already suppresses 0500_400E for the same reason.
                        short_code = f"{(attr >> 16) & 0xFFFF:04X}_{code & 0xFFFF:04X}"
                        if short_code in _HMS_USER_ACTION_CODES:
                            self._cancel_echo_seen = True
                            continue
                        # Catalog has both 8-char keys (base class) and 16-char keys
                        # (specific variants). The full 16-char identifier preserves the
                        # 32 bits of attr_low + code_high that short_code discards — that's
                        # the firmware's matching key, so try it first and fall back.
                        full_code = f"{attr:08X}{code:08X}"
                        if full_code == HMS_MQTT_VERIFY_FAILED:
                            verify_failed = True
                        actions = get_actions_for_error_code(self.serial_number[:3], full_code)
                        if not actions:
                            actions = get_actions_for_error_code(self.serial_number[:3], short_code.replace("_", ""))
                        self.state.hms_errors.append(
                            HMSError(
                                code=f"0x{code:x}" if code else "0x0",
                                attr=attr,
                                module=module,
                                severity=severity,
                                actions=actions,
                                job_id=self.state.subtask_id,
                                full_code=full_code,
                            )
                        )
            self._apply_mqtt_verify_state(verify_failed)
            if self._setup_attempt_hms_frame is not None:
                # The attempt's whole report, hidden entries included: hiding is applied when it is read.
                self._setup_attempt_hms_frame.hms_array = [
                    e for e in self.state.hms_errors if len(e.full_code or "") != 8
                ]
            self._apply_hms_mutes_after_rebuild()

        # Parse print_error - this is a different error format than HMS
        # print_error is a 32-bit integer where:
        #   - High 16 bits contain module info (e.g., 0x0500)
        #   - Low 16 bits contain error code (e.g., 0x8061)
        # Format on printer screen: [0500-8061] -> short code: 0500_8061
        register_entry: HMSError | None = None
        register_moved = False
        if "print_error" in data:
            print_error = data["print_error"]
            # ``print_error`` is a SCALAR register: whatever 8-char entry the
            # previous value put into the list is superseded by this push —
            # including by 0, the firmware's "cleared". The hms[] list above
            # rebuilds wholesale for the same reason; append-only here left a
            # resolved fault on the card until some later push happened to
            # carry hms[] (stuck error, measured live 2026-08-27) — and a
            # stale 8-char runout code also kept the runout detector armed.
            # print_error entries are the 8-char full_codes; hms[] entries are
            # 16-char and are not touched here.
            #
            # One exception: the device-busy NOISE a reconnect storm emits
            # mid-print (0500_4004 while in an active print state, suppressed
            # and cleared below) is not the register honestly moving — treating
            # it as a supersede would take an unrelated standing fault down
            # with the noise, which is exactly what the narrow guard promises
            # not to do.
            _busy_noise = False
            if print_error:
                _pe_short = f"{(print_error >> 16) & 0xFFFF:04X}_{print_error & 0xFFFF:04X}"
                _busy_noise = _pe_short == _DEVICE_BUSY_CODE and self.state.state in _ACTIVE_PRINT_STATES
            if not _busy_noise:
                register_moved = True
                self.state.hms_scalar_reported = True
                self.state.hms_errors = [e for e in self.state.hms_errors if len(e.full_code or "") != 8]
                # The register moved: an earlier cancel echo no longer stands (set again below when
                # this value is one).
                self._cancel_echo_seen = False
            if print_error and print_error != 0:
                # Extract components: MMMMEEEE -> MMMM_EEEE
                module = (print_error >> 16) & 0xFFFF  # High 16 bits (e.g., 0x0500)
                error = print_error & 0xFFFF  # Low 16 bits (e.g., 0x8061)

                # Values below 0x4000 are status/phase indicators, not real errors.
                # All known HMS errors use 0x4xxx (fatal), 0x8xxx (warning), 0xCxxx (prompt).
                # Some firmware sends low values like 0x0002 during normal printing.
                if error < 0x4000:
                    pass  # Skip - not a real error
                else:
                    # Store in a format that matches the community error database
                    # attr stores the full 32-bit value for reconstruction
                    # code stores the short format string for lookup
                    short_code = f"{module:04X}_{error:04X}"

                    logger.debug(
                        f"[{self.serial_number}] print_error: {print_error} (0x{print_error:08x}) -> short_code={short_code}"
                    )

                    # Same user-action filter as the hms[] branch above —
                    # print_error carries the same cancel echoes (e.g.
                    # 0500_400E) and they must not surface as faults on the
                    # printer card.
                    if short_code in _HMS_USER_ACTION_CODES:
                        # Not a fault -- but it IS the printer saying a person cancelled the print,
                        # and the completion below reads it as that.
                        self._cancel_echo_seen = True
                    elif short_code == _DEVICE_BUSY_CODE and self.state.state in _ACTIVE_PRINT_STATES:
                        self._clear_device_busy(print_error)
                    else:
                        # Bambu's HMS catalog keys by 3-letter device code (SN prefix)
                        # and a 16-char short error code without the underscore.
                        actions = get_actions_for_error_code(self.serial_number[:3], short_code.replace("_", ""))
                        # print_error is already 32-bit — f"{print_error:08X}" is the
                        # firmware's matching key with no truncation. Snapshot the live
                        # subtask_id so later job changes don't invalidate the action.
                        register_entry = HMSError(
                            code=f"0x{error:x}",
                            attr=print_error,  # Store full value for display
                            module=module >> 8,  # High byte of module (e.g., 0x05)
                            severity=_print_error_severity(error),
                            actions=actions,
                            job_id=self.state.subtask_id,
                            full_code=f"{print_error:08X}",
                        )
                        # Only add if not already in HMS errors (avoid duplicates)
                        existing_short_codes = {e.short_code for e in self.state.hms_errors}
                        if short_code not in existing_short_codes:
                            self.state.hms_errors.append(register_entry)

        self._absorb_setup_attempt_hms(register_entry, register_moved)

        # Runout detection runs after BOTH error channels are parsed — the
        # ``hms[]`` rebuild and the ``print_error`` append above — so one scan
        # of ``state.hms_errors`` covers them. The spool-loaded watch checks
        # every print push: the replacement's RFID uuid arrives via print.ams.
        try:
            self._detect_runout_signals()
            self._check_spool_loaded()
        except Exception as e:
            logger.warning("[%s] runout detector failed: %s", self.serial_number, e)

        # AMS Settings — newer firmware embeds the four toggles into the print
        # ``cfg`` field as a hex-string bitfield (BS DeviceManager.cpp:4204).
        # bit 0 = DetectOnInsert, bit 1 = DetectOnPowerup,
        # bit 17 = DetectRemain, bit 18 = AutoRefill.
        # Older builds report the first three under print.ams.{insert,power_on,
        # calibrate_remain}_flag — that path is handled in _handle_ams_data().
        # Respect the 3 s hold-timer in both cases.
        #
        # ⚠️ Status frames only. Every ``project_file`` — ours and Bambu
        # Studio's — carries a per-job ``cfg`` the printer echoes back in its
        # ack, and it read as "auto-refill, detect-on-insert and remaining
        # capacity all OFF". It stuck on the families that send cfg only in a
        # full status dump (P1, A1) (upstream #3040).
        cfg_raw = data.get("cfg") if is_printer_status_frame(data) else None
        if isinstance(cfg_raw, str) and cfg_raw:
            try:
                _cfg_int = int(cfg_raw, 16)
            except ValueError:
                _cfg_int = None
            if _cfg_int is not None:
                _cfg_now = time.time()
                _hold_ttl = 3.0

                def _ams_cfg_hold_active(flag_name: str) -> bool:
                    ts = self.state.ams_settings_hold.get(flag_name)
                    return ts is not None and (_cfg_now - ts) < _hold_ttl

                if not _ams_cfg_hold_active("ams_insertion_update"):
                    self.state.ams_insertion_update = bool((_cfg_int >> 0) & 0x1)
                if not _ams_cfg_hold_active("ams_power_on_update"):
                    self.state.ams_power_on_update = bool((_cfg_int >> 1) & 0x1)
                if not _ams_cfg_hold_active("ams_remain_capacity"):
                    self.state.ams_remain_capacity = bool((_cfg_int >> 17) & 0x1)
                if not _ams_cfg_hold_active("ams_auto_switch_filament"):
                    self.state.ams_auto_switch_filament = bool((_cfg_int >> 18) & 0x1)

        # AMS firmware switch — BS ``DevAmsSystemFirmwareSwitch::ParseFirmwareSwitch``
        # (DevFilaAmsSetting.cpp). Lives under ``upgrade_state``, not under ``ams``.
        #
        # The list is the source of BOTH the ids and the labels. BS builds its
        # combo box from ``m_name`` per entry and never carries a name of its
        # own, which is the only safe shape: the two A1 personalities are
        # IDX_LITE = 0 and IDX_AMS_AMS2_AMSHT = 1, and a label paired with the
        # wrong id reflashes the AMS into the other one.
        _upgrade_state = data.get("upgrade_state")
        if isinstance(_upgrade_state, dict) and "status" in _upgrade_state:
            self.state.firmware_upgrade_status = str(_upgrade_state["status"] or "") or None
        if isinstance(_upgrade_state, dict):
            # Two states in which the printer will not print until its firmware
            # is dealt with. BS ``DevUpgrade::ParseV1_0`` reads both from this
            # same block, and they arrive over LAN like everything else here —
            # ⚠️ despite belonging to a flow that otherwise needs the cloud.
            #
            # ``consistency_request`` is the one that matters on an offline
            # farm: BS's wording is "The firmware version is abnormal. Repairing
            # and updating are required before printing." That is a module
            # version MISMATCH, which is exactly what an SD-card update can
            # leave behind when one module takes the new firmware and another
            # does not — the path our own bulk-firmware feature uses.
            #
            # Without these two the printer simply stops accepting work and the
            # card shows nothing at all. Reading them does not require being
            # able to answer them; see the registry (N3) for that half.
            if isinstance(_upgrade_state.get("consistency_request"), bool):
                self.state.firmware_consistency_request = _upgrade_state["consistency_request"]
            if isinstance(_upgrade_state.get("force_upgrade"), bool):
                self.state.firmware_force_upgrade = _upgrade_state["force_upgrade"]

        # ``device.extruder.info[].info`` bit 1 = filament present in that
        # extruder. Parsed here rather than beside the nozzle temperatures
        # because the only reader is the AMS-firmware-switch refusal, and BS
        # reads the same bit for the same reason.
        _ext = (data.get("device") or {}).get("extruder") if isinstance(data.get("device"), dict) else None
        if isinstance(_ext, dict) and isinstance(_ext.get("info"), list):
            _backup_groups = dict(self.state.ams_backup_groups or {})
            _backup_groups_changed = False
            for _idx, _entry in enumerate(_ext["info"]):
                if not isinstance(_entry, dict):
                    continue
                _ext_id = _entry.get("id")
                try:
                    _ext_id = int(_ext_id)
                except (TypeError, ValueError):
                    _ext_id = _idx
                if "filam_bak" in _entry:
                    _groups = decode_filam_bak_groups(_entry["filam_bak"], self._ams_types())
                    if _groups is not None:
                        _backup_groups[_ext_id] = _groups
                        _backup_groups_changed = True
                if "info" not in _entry:
                    continue
                try:
                    _info_int = int(_entry["info"])
                except (TypeError, ValueError):
                    continue
                self.state.ext_has_filament[_ext_id] = bool((_info_int >> 1) & 0x1)
                # Bit 3 of the same word — BS ``m_has_nozzle``, which gates the
                # nozzle temperature control. ⚠️ Absence is NOT "no hotend": BS
                # defaults the field to true with the reason in a comment ("A/P
                # series does not support nozzle detection"), so only a machine
                # that reports the word at all may ever answer False here.
                self.state.ext_has_nozzle[_ext_id] = bool((_info_int >> 3) & 0x1)
            if _backup_groups_changed:
                self.state.ams_backup_groups = _backup_groups

        _ams_fw = _upgrade_state.get("mc_for_ams_firmware") if isinstance(_upgrade_state, dict) else None
        if isinstance(_ams_fw, dict):
            # One hold covers the whole block: a switch we just asked for must
            # not be undone by the report that was already in flight. Same 3 s
            # TTL as every other AMS setting.
            _fw_ts = self.state.ams_settings_hold.get("ams_firmware_switch")
            if _fw_ts is None or (time.time() - _fw_ts) >= 3.0:
                firmwares = _ams_fw.get("firmware")
                if isinstance(firmwares, list):
                    parsed: list[dict] = []
                    for item in firmwares:
                        if not isinstance(item, dict) or "id" not in item:
                            continue
                        try:
                            fw_id = int(item["id"])
                        except (TypeError, ValueError):
                            continue
                        parsed.append(
                            {
                                "id": fw_id,
                                "name": str(item.get("name") or ""),
                                "version": str(item.get("version") or ""),
                            }
                        )
                    # BS keys a std::map, so entries arrive ordered by id and a
                    # duplicate id keeps the last one. Mirror both.
                    self.state.ams_firmwares = sorted({fw["id"]: fw for fw in parsed}.values(), key=lambda fw: fw["id"])

                # An id the list does not contain resets the field rather than
                # being kept — BS does exactly this, and a stale id would point
                # the picker at an entry that no longer exists.
                _known = {fw["id"] for fw in self.state.ams_firmwares}
                if "current_firmware_id" in _ams_fw:
                    try:
                        _sel = int(_ams_fw["current_firmware_id"])
                    except (TypeError, ValueError):
                        _sel = None
                    self.state.ams_firmware_idx_sel = _sel if _sel in _known else None
                if "current_run_firmware_id" in _ams_fw:
                    try:
                        _run = int(_ams_fw["current_run_firmware_id"])
                    except (TypeError, ValueError):
                        _run = None
                    # BS's IDX_DC (-1) is "not reported"; None says the same
                    # thing without a magic number leaking to the frontend.
                    self.state.ams_firmware_idx_run = _run if _run in _known else None
                if "status" in _ams_fw:
                    self.state.ams_firmware_status = str(_ams_fw["status"] or "") or None

        # Parse home_flag first so SD-card / door detection below can use it.
        # Bit 8 = HAS_SDCARD_NORMAL, bit 9 = HAS_SDCARD_ABNORMAL, bit 11 = store-to-SD,
        # bit 18 = wired network, bit 23 = door-open (X1 family only).
        home_flag = None
        if "home_flag" in data:
            home_flag = data["home_flag"]
            # Convert to unsigned 32-bit if negative
            if home_flag < 0:
                home_flag = home_flag & 0xFFFFFFFF

        # AMS Settings — X1 / P1 family ship the "remaining capacity estimate"
        # and "filament backup" toggles in ``home_flag`` (BS DeviceManager.cpp
        # parse_home_flag — bit 7 = DetectRemain, bit 10 = AutoRefill). Newer
        # firmware uses the ``cfg`` hex string path instead (handled above);
        # both paths are idempotent and respect the same 3 s hold-timer.
        if home_flag is not None:
            _hf_now = time.time()
            _hf_ttl = 3.0

            def _hf_hold_active(flag_name: str) -> bool:
                ts = self.state.ams_settings_hold.get(flag_name)
                return ts is not None and (_hf_now - ts) < _hf_ttl

            if not _hf_hold_active("ams_remain_capacity"):
                self.state.ams_remain_capacity = bool((home_flag >> 7) & 0x1)
            if not _hf_hold_active("ams_auto_switch_filament"):
                self.state.ams_auto_switch_filament = bool((home_flag >> 10) & 0x1)

        # SD card presence.
        # Use the top-level `sdcard` field with a permissive truthy check covering
        # the bool / int / "HAS_SDCARD_NORMAL" variants that different firmware
        # revisions emit. We do NOT derive it from home_flag — heartbeat pushes
        # clear bits 8-9 even when a card is inserted, which made the UI badge
        # flap. The only remaining consumer is the firmware-update precondition
        # check in firmware_update.py; other callers were removed upstream.
        if "sdcard" in data:
            raw_sdcard = data["sdcard"]
            if isinstance(raw_sdcard, str):
                # ⚠️ Was ``"HAS_SDCARD" in value`` — a SUBSTRING test, so
                # ``HAS_SDCARD_ABNORMAL`` and ``HAS_SDCARD_READONLY`` both
                # matched and a card the printer is complaining about read as
                # healthy. Match the state, not a prefix of its name.
                _sd = raw_sdcard.strip().upper()
                self.state.sdcard_state = {
                    "HAS_SDCARD_NORMAL": SDCARD_NORMAL,
                    "HAS_SDCARD_ABNORMAL": SDCARD_ABNORMAL,
                    "HAS_SDCARD_READONLY": SDCARD_READONLY,
                    "NORMAL": SDCARD_NORMAL,
                    "TRUE": SDCARD_NORMAL,
                    "1": SDCARD_NORMAL,
                }.get(_sd, SDCARD_NONE)
            else:
                # BS ``DevStorage::ParseV1_0``: the legacy bool is NORMAL or nothing.
                self.state.sdcard_state = SDCARD_NORMAL if raw_sdcard else SDCARD_NONE
            self.state.sdcard = self.state.sdcard_state == SDCARD_NORMAL
            self.state.sdcard_state_seen = True

        # New protocol: ``aux`` bits 12-13 carry the same four states
        # (BS ``m_storage->set_sdcard_state(get_flag_bits(aux, 12, 2))``).
        # ⚠️ ``aux`` is the one member of the cfg/fun/aux/stat quartet nothing
        # here read — the latch detected it and then parsed the other three.
        _aux_bits = parse_hex_bitfield(data.get("aux"))
        if _aux_bits is not None:
            self.state.sdcard_state = (_aux_bits >> 12) & 0x3
            self.state.sdcard = self.state.sdcard_state == SDCARD_NORMAL
            self.state.sdcard_state_seen = True
            # BS ``m_has_timelapse_kit = get_flag_bits(aux, 26, 1)``. An add-on
            # that gives a machine somewhere to write a timelapse when its card
            # slot cannot — which is why it can excuse a missing SD card.
            self.state.has_timelapse_kit = bool((_aux_bits >> 26) & 0x1)

        # Store-sent-files-to-SD toggle (home_flag bit 11).
        if home_flag is not None:
            store_to_sdcard = bool((home_flag >> 11) & 1)
            if store_to_sdcard != self.state.store_to_sdcard:
                logger.debug(
                    f"[{self.serial_number}] store_to_sdcard changed: {self.state.store_to_sdcard} -> {store_to_sdcard}"
                )
            self.state.store_to_sdcard = store_to_sdcard

        # Door open detection. The door-open bit is bit 23, but WHICH field
        # carries it is model-dependent (``door_sensor_field``): the X1 family
        # (X1/X1C/X1E) uses ``home_flag`` bit 23; X2D and P2S use ``stat`` bit 23
        # (X2D verified on hardware — its home_flag bit 23 never flips, its ``stat``
        # bit 23 does; P2S inferred from the shared X2D/P2S door-sensor part — see
        # DOOR_SENSOR_STAT_MODELS in printer_models.py). Other enclosed models expose
        # no trustworthy bit, so the field is None and we skip them (avoids the
        # misleading permanent "Door Closed" / flapping badges previously seen on
        # P1S/H2*).
        from backend.app.utils.printer_models import door_sensor_field

        _door_field = door_sensor_field(self.model)
        if _door_field:
            _door_raw = None
            if _door_field == "home_flag":
                _door_raw = home_flag
            elif _door_field == "stat":
                _stat = data.get("stat")
                if _stat is not None:
                    try:
                        _door_raw = int(str(_stat), 16)
                    except (ValueError, TypeError):
                        _door_raw = None
            if _door_raw is not None:
                door_open = (_door_raw & 0x00800000) != 0
                if door_open != self.state.door_open:
                    logger.debug(
                        "[%s] door_open changed: %s -> %s (%s=0x%08X)",
                        self.serial_number,
                        self.state.door_open,
                        door_open,
                        _door_field,
                        _door_raw,
                    )
                self.state.door_open = door_open

        # Parse timelapse status (recording active during print)
        # Status frames only: the project_file ack echoes the timelapse the job
        # ASKED for, which is a request, not the recorder's state (#3040).
        if "timelapse" in data and is_printer_status_frame(data):
            logger.debug("[%s] timelapse field: %s", self.serial_number, data["timelapse"])
            self.state.timelapse = data["timelapse"] is True
            # Track if timelapse was ever active during this print
            if self.state.timelapse and self._was_running:
                self._timelapse_during_print = True

        # Parse ipcam/live view status
        if "ipcam" in data:
            ipcam_data = data["ipcam"]
            logger.debug("[%s] ipcam field: %s", self.serial_number, ipcam_data)
            if isinstance(ipcam_data, dict):
                # Check ipcam_record field for live view status
                self.state.ipcam = ipcam_data.get("ipcam_record") == "enable"
                # Bambu Studio's reading (DeviceManager.cpp, has_ipcam): only when the field is present — a delta
                # without it keeps the last word — and only from the printer's own status, never a command echo.
                # Exactly the strings "1"/"0"; anything else is unknown, not "no camera".
                if "ipcam_dev" in ipcam_data and is_printer_status_frame(data):
                    reported = ipcam_data["ipcam_dev"]
                    camera = True if reported == "1" else False if reported == "0" else None
                    if camera is not self.state.ipcam_dev:
                        self.builtin_camera_skip_logged = False  # a new state may be reported once again
                    self.state.ipcam_dev = camera
                # Check timelapse field (H2D sends it here, not in xcam)
                if "timelapse" in ipcam_data:
                    timelapse_enabled = ipcam_data.get("timelapse") == "enable"
                    if timelapse_enabled != self.state.timelapse:
                        logger.debug(
                            f"[{self.serial_number}] timelapse changed (from ipcam): {self.state.timelapse} -> {timelapse_enabled}"
                        )
                    self.state.timelapse = timelapse_enabled
                    # Track if timelapse was ever active during this print
                    if self.state.timelapse and self._was_running:
                        self._timelapse_during_print = True
                        logger.debug("[%s] Timelapse detected during print (from ipcam)", self.serial_number)
            else:
                self.state.ipcam = ipcam_data is True

        # Parse WiFi signal strength (dBm)
        if "wifi_signal" in data:
            wifi_signal = data["wifi_signal"]
            logger.debug("[%s] wifi_signal received: %s", self.serial_number, wifi_signal)
            if isinstance(wifi_signal, (int, float)):
                self.state.wifi_signal = int(wifi_signal)
            elif isinstance(wifi_signal, str):
                # Handle string format like "-52dBm"
                try:
                    self.state.wifi_signal = int(wifi_signal.replace("dBm", "").strip())
                except ValueError:
                    pass  # Ignore unparseable wifi_signal strings; field is non-critical

            # Detect ethernet connection: printers on ethernet with WiFi disabled
            # report a hardcoded wifi_signal of -90 dBm. Real WiFi signals vary
            # (typically -30 to -80 dBm). Only check models with an ethernet port.
            from backend.app.utils.printer_models import has_ethernet

            if has_ethernet(self.model):
                self.state.wired_network = self.state.wifi_signal == -90

        # Parse print speed level (1=silent, 2=standard, 3=sport, 4=ludicrous)
        if "spd_lvl" in data:
            new_speed = data["spd_lvl"]
            if new_speed != self.state.speed_level:
                logger.debug(
                    "[%s] speed_level changed: %s -> %s", self.serial_number, self.state.speed_level, new_speed
                )
            self.state.speed_level = new_speed

        # Parse skipped objects from printer status (s_obj field)
        # This allows us to restore skipped objects state after reconnection
        if "s_obj" in data:
            s_obj = data["s_obj"]
            if isinstance(s_obj, list):
                # Update skipped objects from printer's list
                new_skipped = [int(oid) for oid in s_obj if isinstance(oid, (int, str))]
                if new_skipped != self.state.skipped_objects:
                    logger.debug("[%s] skipped_objects updated from printer: %s", self.serial_number, new_skipped)
                    self.state.skipped_objects = new_skipped
                    self._notify_skipped_objects_changed()

        # Parse chamber light status from lights_report
        if "lights_report" in data:
            lights = data["lights_report"]
            logger.debug("[%s] lights_report: %s", self.serial_number, lights)
            if isinstance(lights, list):
                for light in lights:
                    if isinstance(light, dict) and light.get("node") == "chamber_light":
                        new_light_state = light.get("mode") == "on"
                        # The first report of a connection is a sync, not a switch:
                        # nobody flipped anything, we just did not know yet. Only a
                        # later change is reported onward, so the camera-light lease
                        # never mistakes a reconnect for the operator taking over.
                        first_report = not self.state.has_chamber_light
                        changed = new_light_state != self.state.chamber_light
                        if changed:
                            logger.debug(
                                f"[{self.serial_number}] chamber_light changed: {self.state.chamber_light} -> {new_light_state}"
                            )
                        self.state.has_chamber_light = True
                        self.state.chamber_light = new_light_state
                        if changed and not first_report and self.on_lights_report:
                            try:
                                self.on_lights_report(new_light_state)
                            except Exception as e:
                                logger.warning("[%s] on_lights_report failed: %s", self.serial_number, e)
                        break

        # Parse nozzle hardware info (single nozzle printers).
        #
        # From a STATUS frame only (upstream f45cc599f): we put ``nozzle_diameter``
        # on ``extrusion_cali_set`` / ``_del`` / ``_sel``, and a command's answer
        # carries the sender's fields back in this same envelope. Read as
        # hardware, saving a 0.6 profile on a printer with 0.4 fitted made
        # ``slot_nozzle`` hand 0.6 to every binder until the next full status.
        # BambuStudio takes only ``cali_idx`` from that answer (DevCalib.cpp) and
        # the nozzle from status. Parity with its code; the echo on current
        # firmware was not captured.
        nozzle_is_status = is_printer_status_frame(data)
        if "nozzle_type" in data and nozzle_is_status:
            _apply_nozzle_type(self.state.nozzles[0], data["nozzle_type"])
        if "nozzle_diameter" in data and nozzle_is_status:
            self.state.nozzles[0].nozzle_diameter = str(data["nozzle_diameter"])

        # Parse nozzle hardware info (dual nozzle printers - H2D series), filed by
        # MQTT extruder as ``device.nozzle.info`` files them: 0 is the RIGHT
        # nozzle, 1 the LEFT (BS ``DevNozzleSystem``). These flat keys were filed
        # left -> 0, so one H2D read two ways depending on its firmware's report.
        # Left nozzle: MQTT extruder 1
        if "left_nozzle_type" in data:
            _apply_nozzle_type(self.state.nozzles[1], data["left_nozzle_type"])
        if "left_nozzle_diameter" in data:
            self.state.nozzles[1].nozzle_diameter = str(data["left_nozzle_diameter"])
        # Right nozzle: MQTT extruder 0
        if "right_nozzle_type" in data:
            _apply_nozzle_type(self.state.nozzles[0], data["right_nozzle_type"])
        if "right_nozzle_diameter" in data:
            self.state.nozzles[0].nozzle_diameter = str(data["right_nozzle_diameter"])

        # Alternative format for dual nozzle (nozzle_type_2, etc.)
        if "nozzle_type_2" in data:
            _apply_nozzle_type(self.state.nozzles[1], data["nozzle_type_2"])
        if "nozzle_diameter_2" in data:
            self.state.nozzles[1].nozzle_diameter = str(data["nozzle_diameter_2"])

        # H2D/H2C series: Nozzle hardware info is in device.nozzle.info array
        if "device" in data and isinstance(data["device"], dict):
            device = data["device"]
            nozzle_data = device.get("nozzle", {})
            nozzle_info = nozzle_data.get("info", [])
            # Which rack position a swap is headed for, and where it came from.
            # ⚠️ Sticky on purpose: the printer pushes these only when they
            # change, so an absent key must leave the last known value alone
            # rather than reset it to None — dispatch reads them to decide which
            # physical nozzle the job is about to print with.
            if isinstance(nozzle_data, dict):
                for key, attr in (("src_id", "nozzle_rack_src_id"), ("tar_id", "nozzle_rack_tar_id")):
                    if key not in nozzle_data:
                        continue
                    try:
                        parsed_id = int(nozzle_data[key])
                    except (TypeError, ValueError):
                        continue
                    if getattr(self.state, attr) != parsed_id:
                        setattr(self.state, attr, parsed_id)
                        # DEBUG, not INFO: these move on every tool change, so a
                        # long multi-material print would otherwise write
                        # thousands of lines. The dispatch log records both
                        # values once per print, which is where triage needs them.
                        logger.debug("[%s] %s -> %s", self.serial_number, attr, parsed_id)
            if isinstance(nozzle_info, list):
                # H2 series: nozzle_info contains extended nozzle data (wear, serial,
                # max_temp, etc.) for all nozzles: L/R hotend (IDs 0,1) and rack slots
                # (IDs 16-21 on H2C). Store ALL entries so the frontend can use them
                # for hover cards on both the L/R indicator and the nozzle rack card.
                if nozzle_info:
                    self.state.nozzle_rack = sorted(
                        [
                            {
                                "id": n.get("id", i),
                                "type": str(n.get("type", "")),
                                "diameter": str(n.get("diameter", "")),
                                "wear": n.get("wear"),
                                "stat": n.get("stat"),
                                # H2C uses "tm", H2D uses "max_temp"
                                "max_temp": n.get("max_temp") or n.get("tm", 0),
                                # H2C uses "sn", H2D uses "serial_number"
                                "serial_number": str(n.get("serial_number") or n.get("sn", "")),
                                # H2C uses "color_m", H2D uses "filament_colour"
                                "filament_color": str(n.get("filament_colour") or n.get("color_m", "")),
                                # H2C uses "fila_id", H2D uses "filament_id"
                                "filament_id": str(n.get("filament_id") or n.get("fila_id", "")),
                                "filament_type": str(n.get("tray_type", "") or n.get("filament_type", "")),
                                "print_time_s": nozzle_counter(n.get("p_t")),
                                "switch_count": nozzle_counter(n.get("c_t")),
                                # A direct-connected rack (H3C, P3C): the hotend's
                                # fixed dock 0..N-1 (PrintTool addr + 1), its own
                                # temperature (bits 0-15 current, 16-31 target) and
                                # the sub-AMS units bound to it — shown, not acted on.
                                **_direct_rack_nozzle_fields(n),
                            }
                            for i, n in enumerate(nozzle_info)
                        ],
                        key=lambda x: x["id"],
                    )
                    if not hasattr(self, "_nozzle_rack_logged") and nozzle_info:
                        self._nozzle_rack_logged = True
                        logger.debug(
                            "[%s] Nozzle info: %d entries, IDs: %s",
                            self.serial_number,
                            len(nozzle_info),
                            [n.get("id") for n in nozzle_info],
                        )
                for nozzle in nozzle_info:
                    idx = nozzle.get("id", 0)
                    if idx < len(self.state.nozzles):
                        if "type" in nozzle and nozzle["type"]:
                            _apply_nozzle_type(self.state.nozzles[idx], nozzle["type"])
                        if "diameter" in nozzle:
                            self.state.nozzles[idx].nozzle_diameter = str(nozzle["diameter"])

        self._request_fitted_kprofile_tables()

        # Normalize vt_tray to list before storing (some firmware sends a dict)
        if "vt_tray" in data and isinstance(data["vt_tray"], dict):
            data["vt_tray"] = [data["vt_tray"]]

        # Preserve AMS, vt_tray, ams_extruder_map, and mapping data when updating raw_data
        # (these fields aren't sent in every MQTT push, only when changed)
        ams_data = self.state.raw_data.get("ams")
        vt_tray_data = self.state.raw_data.get("vt_tray")
        ams_extruder_map_data = self.state.raw_data.get("ams_extruder_map")
        mapping_data = self.state.raw_data.get("mapping")
        self.state.raw_data = data

        # Restore preserved fields immediately after raw_data assignment
        if ams_data is not None:
            self.state.raw_data["ams"] = ams_data
        elif not isinstance(self.state.raw_data.get("ams"), list):
            # ``raw_data["ams"]`` is the merged unit list and only the AMS handler writes it. A frame
            # the handler stored nothing for -- a partial first update after a connect -- must not
            # leave its own ``ams`` dict here: every reader would walk the dict's keys as units.
            self.state.raw_data.pop("ams", None)
        if vt_tray_data is not None:
            self.state.raw_data["vt_tray"] = vt_tray_data
        if ams_extruder_map_data is not None:
            self.state.raw_data["ams_extruder_map"] = ams_extruder_map_data
        if mapping_data is not None and "mapping" not in data:
            self.state.raw_data["mapping"] = mapping_data

        # Parse developer LAN mode from "fun" field
        if "fun" in data:
            try:
                fun_val = data["fun"]
                fun_int = fun_val if isinstance(fun_val, int) else int(fun_val, 16)
                new_dev_mode = (fun_int & 0x20000000) == 0
                if new_dev_mode != self.state.developer_mode:
                    self.state.developer_mode = new_dev_mode
                    if self.on_state_change:
                        self.on_state_change(self.state)
            except (ValueError, TypeError):
                pass
        elif self.state.developer_mode is None and not self._dev_mode_probed:
            # Two-phase developer mode probe:
            # 1) Wait for a "large" status push (len > 30) confirming printer is streaming
            # 2) Wait at least 5s after connect so the printer has time to send "fun" naturally
            if not self._dev_mode_needs_probe and len(data) > 30:
                self._dev_mode_needs_probe = True
            if self._dev_mode_needs_probe and time.monotonic() - self._connect_time >= 5.0:
                self._probe_developer_mode()
            elif self._dev_mode_needs_probe:
                logger.debug(
                    "[%s] Deferring developer mode probe (%.1fs since connect, need 5s)",
                    self.serial_number,
                    time.monotonic() - self._connect_time,
                )
        elif self._dev_mode_probed and self._dev_mode_probe_seq is not None:
            # Probe sent but no response yet - check for timeout
            elapsed = time.monotonic() - self._dev_mode_probe_time
            if elapsed > 10.0:
                self._dev_mode_probe_failures += 1
                logger.warning(
                    "[%s] Developer mode probe timed out after %.0fs (attempt %d)",
                    self.serial_number,
                    elapsed,
                    self._dev_mode_probe_failures,
                )
                self._dev_mode_probe_seq = None
                if self._dev_mode_probe_failures >= 2:
                    self.force_reconnect_stale_session("developer mode probe unanswered 2×")
                else:
                    self._dev_mode_probed = False  # Allow retry

        # Zombie session detection: if an ams_filament_setting command has been
        # pending for >10s with no response, the publish path is likely dead (#887).
        if self._last_ams_cmd_time > 0:
            elapsed = time.monotonic() - self._last_ams_cmd_time
            if elapsed > 10.0:
                self._ams_cmd_unanswered += 1
                logger.warning(
                    "[%s] ams_filament_setting unanswered for %.0fs (count=%d)",
                    self.serial_number,
                    elapsed,
                    self._ams_cmd_unanswered,
                )
                self._last_ams_cmd_time = 0.0  # don't re-trigger on next push_status
                if self._ams_cmd_unanswered >= 2:
                    self.force_reconnect_stale_session("ams_filament_setting unanswered 2×")
                    self._ams_cmd_unanswered = 0

        # Log mapping data when received (for usage tracking debugging)
        if "mapping" in data:
            logger.debug("[%s] MQTT mapping field: %s", self.serial_number, data["mapping"])

        # Log state transitions for debugging
        if "gcode_state" in data and self.state.state != self._previous_gcode_state:
            logger.debug(
                f"[{self.serial_number}] gcode_state: {self._previous_gcode_state} -> {self.state.state}, "
                f"file: {self.state.gcode_file}, subtask: {self.state.subtask_name}"
            )

        # Track RUNNING state for more robust completion detection
        if new_print_boundary:
            # Reset completion tracking for new print
            self._was_running = True
            self._completion_triggered = False
            self._cancel_echo_seen = False
            # Runout detector memory is per-print: a spool that ran out last
            # print may legitimately run out again this one.
            self._runout_fired.clear()
            # This print began under our watch, so its journal cannot already
            # hold a runout — nothing to recover, and the detector is armed.
            self._runout_seeded = True
            self._runout_watch.clear()
            # #1721: rearm the end-of-print finish-photo trigger for the new print
            self._finish_photo_captured = False
            # The layer memory was reset before this frame's counters above.
            self._last_valid_progress = 0.0
            # Clear and seed tray change log for mid-print usage splitting
            self.state.tray_change_log.clear()
            # The stored tray_now may be the idle slot from before this print's
            # mapping was captured (#3832).
            self.apply_external_feed()
            tn = self.state.tray_now
            if self._is_journal_tray(tn):
                self.state.tray_change_log.append((tn, 0))
            # last_loaded_tray must NOT survive the print boundary: a
            # consecutive print from the SAME tray otherwise never writes its
            # opening boundary — the report matches the stale value and the
            # journal stays tray-less for the whole print (X2D archive 734,
            # 2026-08-24; the earlier print only had a boundary because a
            # backend restart happened to reset the client).
            self.state.last_loaded_tray = tn if self._is_journal_tray(tn) else -1
            self._last_tail_suppressed = None
            # Watched from its start: nothing to seed, nothing held belongs to it.
            with self._journal_lock:
                self._journal_held = False
                self._journal_pending.clear()
                self._journal_generation += 1
                self._journal_after_gap = False
                self._tail_origin = None
                self._forget_held_order()
                self._journal_lost_from = None
            # Initialize timelapse tracking based on current state
            # NOTE: xcam data is parsed BEFORE this code runs in _process_message,
            # so self.state.timelapse may already be set from this message.
            # We preserve that value instead of blindly resetting to False.
            if self.state.timelapse:
                self._timelapse_during_print = True
                logger.debug("[%s] Timelapse detected at print start", self.serial_number)
            else:
                self._timelapse_during_print = False

        if new_print_boundary:
            self._start_observation = observation
        elif is_file_change:
            self._unproven_observation = observation
        if (new_print_boundary or is_file_change) and self.on_print_start:
            logger.info(
                f"[{self.serial_number}] PRINT START detected - file: {current_file}, "
                f"subtask: {self.state.subtask_name}, is_new: {is_new_print}, is_file_change: {is_file_change}"
            )
            self.on_print_start(
                {
                    "filename": current_file,
                    "subtask_name": self.state.subtask_name,
                    "subtask_id": self.state.subtask_id,
                    "remaining_time": self.state.remaining_time * 60
                    if self.state.remaining_time > 0
                    else None,  # Convert minutes to seconds
                    "raw_data": data,
                    "ams_mapping": self._captured_ams_mapping,
                    "plate_param": self._captured_print_param,
                    "_print_observation": observation,
                }
            )
        elif running_first_observed and self.on_print_running_observed:
            self._inflight_recovery_scheduled = True
            # ⚠️ We joined a print already in flight, so this client's runout
            # dedup is empty while the printer's HMS status is not — every
            # still-active runout code would fire again, at the CURRENT layer.
            # Hold the detector until main.py reads the journal back in
            # (``seed_runout_fired``). Safe here: the detector needs
            # ``_was_running``, set below, so it cannot have fired yet on this
            # client, and the status repeats on every push.
            self._runout_seeded = False
            # Likewise the usage journal: tray reports wait for the seed (``seed_usage_journal``),
            # which must name this print — a seed computed for another one is refused.
            with self._journal_lock:
                self._journal_held = True
                self._journal_after_gap = True
                # The packet's own tray report is already held (its tray branch ran first): the
                # held-report count goes on, only another print's binding changes are dropped.
                self._held_changes = {}
                self._journal_lost_from = None
                journal_generation = self._journal_generation
            # Restart-recovery hook (#1485 follow-up): BamDude started mid-
            # print, so the #1304 first-push guard suppressed on_print_start,
            # but we still need main.py to capture a fresh timelapse baseline
            # before the printer uploads the in-flight MP4. Same payload
            # shape as on_print_start so the consumer can reuse fields.
            logger.info(
                f"[{self.serial_number}] RUNNING observed without PRINT START "
                f"(restart-recovery) - file: {current_file}, subtask: {self.state.subtask_name}"
            )
            self.on_print_running_observed(
                {
                    "filename": current_file,
                    "subtask_name": self.state.subtask_name,
                    "subtask_id": self.state.subtask_id,
                    "remaining_time": self.state.remaining_time * 60 if self.state.remaining_time > 0 else None,
                    "raw_data": data,
                    "ams_mapping": self._captured_ams_mapping,
                    "plate_param": self._captured_print_param,
                    "_journal_generation": journal_generation,
                }
            )

        # A real new print announces its start before its first layer edge.
        # This orders callback invocation, not completion of their async work.
        if boundary_layer_edge is not None and self.on_layer_change:
            self.on_layer_change(*boundary_layer_edge)

        # Detect print completion (FINISH = success, FAILED = error, IDLE = aborted)
        # Use _was_running flag in addition to _previous_gcode_state for more robust detection
        # This handles cases where server restarts during a print
        # While a setup attempt is armed its decision (``_setup_attempt_frame``) is the only
        # one: none of the rules below sees the attempt, and each could close it wrongly.
        should_trigger_completion = (
            not attempt_frame
            and self.state.state in ("FINISH", "FAILED")
            and not self._completion_triggered
            and self.on_print_complete
            and (
                self._previous_gcode_state == "RUNNING"  # Normal transition
                or (self._was_running and self._previous_gcode_state != self.state.state)  # After server restart
                # Pre-print failure (#1111): printer rejected the job during setup
                # — wrong nozzle size, AMS error, etc. The print never reaches
                # RUNNING, so without this branch neither the RUNNING check nor
                # _was_running match and the queue item stays stuck at "printing".
                # Restricted to FAILED from pre-print states so a stale FAILED on
                # first connection (prev=None) still can't accidentally fire.
                or (self.state.state == "FAILED" and self._previous_gcode_state in ("PREPARE", "SLICING"))
            )
        )
        # For IDLE, only trigger if we just came from RUNNING (explicit abort/cancel)
        if (
            not attempt_frame
            and self.state.state == "IDLE"
            and self._previous_gcode_state in ("RUNNING", "PAUSE")
            and self._was_running
            and not self._completion_triggered
            and self.on_print_complete
        ):
            should_trigger_completion = True

        # Log when we FIRST see a terminal state but DON'T trigger completion (diagnostics)
        # Only log on the transition (prev != current) to avoid flooding logs every MQTT update
        if (
            not attempt_frame
            and not should_trigger_completion
            and self.state.state in ("FINISH", "FAILED")
            and self._previous_gcode_state != self.state.state
        ):
            logger.info(
                f"[{self.serial_number}] State is {self.state.state} but completion NOT triggered: "
                f"prev={self._previous_gcode_state}, was_running={self._was_running}, "
                f"already_triggered={self._completion_triggered}, has_callback={bool(self.on_print_complete)}"
            )
            # Mark as triggered so state is clean for the next print cycle
            self._completion_triggered = True

        if should_trigger_completion:
            if self.state.state == "FINISH":
                status = "completed"
            elif self.state.state == "FAILED":
                status = "failed"
            else:
                status = "aborted"
            # A print cancelled on the printer's screen ends in FAILED like a real failure, with the
            # firmware's cancel echo beside it (hardware capture, A1 mini 01.08.01.00: ``print_error``
            # 0x0300400C in the very frame that says RUNNING -> FAILED). The outcome stays ``failed`` --
            # the job belongs among the problem jobs, where the operator finds it (owner, 2026-11-18) --
            # and this only says WHY, so the archive does not read as an unexplained failure. With a
            # real fault on the printer the print did fail: a firmware abort carries the same echo.
            cancelled_on_printer = bool(status == "failed" and self._cancel_echo_seen and not self.state.hms_errors)
            self._cancel_echo_seen = False
            logger.info(
                f"[{self.serial_number}] PRINT COMPLETE detected - state: {self.state.state}, "
                f"status: {status}, file: {self._previous_gcode_file or current_file}, "
                f"subtask: {self.state.subtask_name}, was_running: {self._was_running}, "
                f"timelapse_during_print: {self._timelapse_during_print}"
            )
            timelapse_was_active = self._timelapse_during_print
            # #1721 fallback: if the stage-22 trigger never fired (cancel,
            # external-spool-only, HMS halt, or firmware variant that skips
            # the unload phase) fire the finish-photo moment now. Bed has
            # already dropped, framing is worse, but we still capture.
            # Only on successful completion — aborted/failed prints don't
            # produce a meaningful finish photo.
            if status == "completed" and not self._finish_photo_captured and self.on_finish_photo_moment:
                self._finish_photo_captured = True
                logger.info(
                    f"[{self.serial_number}] FINISH PHOTO MOMENT (FINISH fallback) — "
                    f"stage-22 never fired; capturing at FINISH-state transition"
                )
                self.on_finish_photo_moment(
                    {
                        "trigger": "finish_state",
                        "filename": self._previous_gcode_file or current_file,
                        "subtask_name": self.state.subtask_name,
                        "subtask_id": self.state.subtask_id,
                        "timelapse_was_active": timelapse_was_active,
                    }
                )
            self._completion_triggered = True
            self._was_running = False
            self._timelapse_during_print = False  # Reset for next print
            # Include HMS errors for failure reason detection
            hms_errors_data = self._hms_errors_payload()
            # The storage answer belonged to the print that just ended. Left
            # standing it would answer for the next one — which may well be a
            # screen-started print this topic never announces, on a printer
            # whose files really are on the card.
            self.state.current_project_url = None
            self.on_print_complete(
                {
                    "status": status,
                    "filename": self._previous_gcode_file or current_file,
                    "subtask_name": self.state.subtask_name,
                    "subtask_id": self.state.subtask_id,
                    "raw_data": data,
                    "timelapse_was_active": timelapse_was_active,
                    "cancelled_on_printer": cancelled_on_printer,
                    "hms_errors": hms_errors_data,
                    "ams_mapping": self._captured_ams_mapping,
                    # Last valid progress/layer before firmware reset (for partial usage tracking)
                    "last_progress": self._last_valid_progress,
                    "last_layer_num": self._last_valid_layer_num,
                    # This print's own figures at its terminal frame, copied as scalars: the
                    # accounting runs later, when the live state may describe the next print.
                    **terminal_snapshot_fields(
                        layer_num=self.state.layer_num,
                        total_layers=self.state.total_layers,
                        progress=self.state.progress,
                        progress_counts_start=progress_includes_start_sequence(self.model),
                    ),
                }
            )
            self._captured_ams_mapping = None
            self._captured_print_param = None
        elif attempt_terminal is not None and attempt_terminal[0] is not None and self.on_print_complete:
            self._complete_setup_attempt(*attempt_terminal, data)

        if self.state.state in ("IDLE", "FINISH", "FAILED"):
            self._run_id_unresolved = False
        self._previous_gcode_state = self.state.state
        if is_printer_status_frame(data):
            self._connection_status_state = self.state.state
        if current_file:
            self._previous_gcode_file = current_file

        # Publish only a completed frame. Physical callbacks above keep their
        # established ordering and never execute under this lock.
        from backend.app.services.layer_projection import LayerAddress, LayerSnapshot

        snapshot = LayerSnapshot(
            LayerAddress(self._print_lineage, self._run_boundary_generation, self._layer_identity_revision),
            self.state.state,
            self.state.layer_num,
            self.state.total_layers,
            self._run_id_unresolved,
        )
        with self._layer_snapshot_lock:
            self._layer_snapshot = snapshot
        if self.on_state_change:
            self.on_state_change(self.state)

    def get_layer_snapshot(self):
        with self._layer_snapshot_lock:
            return self._layer_snapshot

    def _probe_developer_mode(self):
        """Probe developer mode by sending an ams_filament_setting for the external slot.

        Some printers (A1/P1 series) never send the "fun" field in MQTT status.
        We detect developer mode by sending a harmless command and checking the response:
        - result="success" → developer mode ON (commands accepted)
        - result="failed", reason="mqtt message verify failed" → developer mode OFF

        The probe re-sends the current external slot config so it's a no-op on success.
        """
        if not self._client or not self.state.connected:
            return
        self._dev_mode_probed = True
        self._dev_mode_needs_probe = False
        self._dev_mode_probe_time = time.monotonic()
        self._sequence_id += 1
        seq = str(self._sequence_id)
        self._dev_mode_probe_seq = seq

        # Build probe command: re-send current external slot config (no-op on success)
        vt_tray = self.state.raw_data.get("vt_tray", []) if self.state.raw_data else []
        current = vt_tray[0] if vt_tray else {}
        probe_tray_id = 0
        if self.tray_layout().direct_rack:
            # A direct rack lists one input per PrintTool, in no promised order:
            # ``vt_tray[0]`` may be another input, and re-sending its settings to
            # 255 would overwrite PrintTool 1's. The entry WITH id 255, in Studio's
            # form (``tray_id`` 254), or no probe at all.
            current = next(
                (t for t in vt_tray if isinstance(t, dict) and str(t.get("id", "")) == "255"),
                None,
            )
            if current is None:
                self._dev_mode_probe_seq = None
                return
            probe_tray_id = 254

        command = {
            "print": {
                "command": "ams_filament_setting",
                "ams_id": 255,
                "tray_id": probe_tray_id,
                "slot_id": 0,
                "tray_info_idx": current.get("tray_info_idx", ""),
                "tray_type": current.get("tray_type", ""),
                "tray_sub_brands": current.get("tray_sub_brands", ""),
                "tray_color": current.get("tray_color", "00000000"),
                "nozzle_temp_min": current.get("nozzle_temp_min", 0),
                "nozzle_temp_max": current.get("nozzle_temp_max", 0),
                "sequence_id": seq,
            }
        }
        setting_id = current.get("setting_id")
        if setting_id:
            command["print"]["setting_id"] = setting_id

        logger.info("[%s] Probing developer mode via ams_filament_setting (seq=%s)", self.serial_number, seq)
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)

    def _handle_dev_mode_probe_response(self, data: dict):
        """Handle response to the developer mode probe command.

        **Three outcomes, not two** (upstream Bambuddy #2732). Reading "anything
        that is not an explicit refusal" as confirmation is what put
        ``developer_mode: pass`` in the support bundle of a printer that had not
        accepted a command all day: this firmware answers the probe with an empty
        result while refusing everything else. An answer we cannot interpret
        leaves the flag at ``None``, and the diagnostic reports ``skip``.
        """
        self._dev_mode_probe_seq = None
        self._dev_mode_probe_failures = 0
        result = data.get("result", "")
        reason = data.get("reason", "")

        if result == "failed" and isinstance(reason, str) and "verify failed" in reason:
            self.state.developer_mode = False
            self._dev_mode_from_hms = False
            logger.info("[%s] Developer mode probe: DISABLED (verification failed)", self.serial_number)
        elif result == "success":
            self.state.developer_mode = True
            self._dev_mode_from_hms = False
            logger.info("[%s] Developer mode probe: ENABLED (result=%r)", self.serial_number, result)
        else:
            logger.info(
                "[%s] Developer mode probe: UNKNOWN — the printer answered without a recognized verdict",
                self.serial_number,
            )
            return

        if self.on_state_change:
            self.on_state_change(self.state)

    def _handle_command_error_reply(self, print_data: dict) -> None:
        """Every command's verdict, read in one place.

        BS has exactly one of these (``DeviceManager.cpp``): when a reply carries
        both ``command`` and a numeric ``err_code``, and its ``sequence_id`` says
        the reply is to something Studio sent, it hands the code to
        ``add_command_error_code_dlg`` — one router for the whole protocol rather
        than a reader bolted onto each sender. We had one reader, for ``set_ctt``,
        added a fix ago; every other command we publish went out and its answer
        was dropped on the floor. A refusal and a success looked identical.

        Three conditions, each load-bearing:

        * **``err_code > 0``.** BS treats zero and negatives as "no error" on this
          channel — it is a status word, not a return value. (``set_ctt`` is a
          separate mechanism on a different field: ``errno``, where the
          informative values are *negative*. Both exist; do not merge them.)
        * **The sequence id is ours.** This topic is shared with the printer's
          screen, the Bambu app and the cloud. Acting on a stranger's failed
          command would report a fault the operator did not cause and cannot
          find.
        * **A real command.** ``push_status`` and friends carry no verdict.

        Deliberately NOT appended to ``state.hms_errors``, which is where
        ``print_error`` goes. Those entries describe a condition the printer keeps
        re-reporting while it lasts, so they clear when it stops. A command error
        is one-shot — nothing ever un-reports it — so it would sit on the printer
        card as a permanent fault. It is kept as the last verdict instead, and
        that is also what makes it answerable: "did the thing I just asked for
        work?" is a question about the most recent command, not a list.
        """
        err = print_data.get("err_code")
        if not isinstance(err, int) or isinstance(err, bool) or err <= 0:
            return
        if not self._is_our_sequence_id(print_data.get("sequence_id")):
            return

        command = print_data.get("command")
        # Same 32-bit shape as ``print_error`` — BS looks both up in the one HMS
        # catalogue (``HMSQuery::is_internal_error`` formats it with %08X).
        module = (err >> 16) & 0xFFFF
        code = err & 0xFFFF
        self.state.last_command_error = {
            "command": command,
            "err_code": err,
            "short_code": f"{module:04X}_{code:04X}",
            "sequence_id": print_data.get("sequence_id"),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        logger.warning(
            "[%s] command %s failed: err_code=%s (%04X_%04X)",
            self.serial_number,
            command,
            err,
            module,
            code,
        )

    def _handle_upgrade_error_reply(self, upgrade_data: dict) -> None:
        """The other half of the command-error router — firmware's own envelope.

        BS keeps two copies of this check because the printer answers firmware
        operations under ``upgrade`` rather than ``print``. Same ``err_code``,
        same sequence-id question, different key. Ours publishes there too:
        ``ams_firmware_switch`` sends ``mc_for_ams_firmware_upgrade``.

        ⚠️ **The ownership test defaults the other way here, and that is BS's
        choice, not an oversight of ours.** In the ``print`` branch a reply must
        pass ``is_studio_cmd`` to be acted on; in this one BS starts from
        ``check_studio_cmd = true`` and only clears it when a ``sequence_id`` is
        present and outside the band. A firmware reply carrying no sequence id at
        all is therefore still surfaced — reasonable, because nothing but a
        deliberate operation puts one on the wire.

        **Why this is worth more than a log line.** ``ams_firmware_switch``
        latches ``ams_firmware_status = "SWITCHING"`` the moment the publish
        succeeds, copying BS, and only a *report* from the printer ever clears
        it. A refusal is not a report. So one declined switch left the AMS type
        picker hidden and ``POST`` answering 409 "already in progress" — for the
        life of the process, with nothing on the way to say otherwise.
        """
        err = upgrade_data.get("err_code")
        if not isinstance(err, int) or isinstance(err, bool) or err <= 0:
            return

        seq = upgrade_data.get("sequence_id")
        if seq is not None and not self._is_our_sequence_id(seq):
            return

        command = upgrade_data.get("command")
        module = (err >> 16) & 0xFFFF
        code = err & 0xFFFF
        self.state.last_command_error = {
            "command": command,
            "err_code": err,
            "short_code": f"{module:04X}_{code:04X}",
            "sequence_id": seq,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        logger.warning(
            "[%s] upgrade command %s failed: err_code=%s (%04X_%04X)",
            self.serial_number,
            command,
            err,
            module,
            code,
        )

        # Release the optimistic latch, or the refusal is indistinguishable from
        # a switch still running. Cleared to None rather than to a guessed
        # status: what the AMS is actually on will arrive in the next report,
        # and inventing a value here would race it.
        if self.state.ams_firmware_status == "SWITCHING":
            self.state.ams_firmware_status = None
            self.state.ams_firmware_idx_sel = None
            self.state.ams_settings_hold.pop("ams_firmware_switch", None)

    def _handle_set_ctt_reply(self, print_data: dict) -> None:
        """The printer's verdict on a chamber setpoint, which we asked for and
        then ignored.

        BS (``DeviceManager.cpp``, the ``set_ctt`` reply branch) surfaces two
        codes to the operator:

        * ``errno == -2`` — **refused.** Low-temperature filament (PLA/PETG/TPU)
          is loaded, so the firmware will not heat the chamber at all.
        * ``errno == -4`` — **silently retargeted.** A setpoint below 40 °C does
          not activate chamber control; the printer sets the target to 0.

        The second is why this matters beyond a log line: the preheat stage waits
        for the chamber to reach its target, and under ``-4`` there is no target
        to reach. It would wait out its whole timeout and then start the print
        into a cold chamber, reporting nothing — the "failed soak that looks
        exactly like a successful one".

        Recorded on state rather than raised: this arrives on the MQTT thread,
        and the caller that wants it (preheat) is elsewhere.
        """
        errno = print_data.get("errno")
        if not isinstance(errno, int) or errno == 0:
            return

        self.state.temperatures["_chamber_set_errno"] = errno
        if errno == -2:
            logger.warning(
                "[%s] set_ctt refused: low-temperature filament (PLA/PETG/TPU) is loaded, "
                "the firmware will not heat the chamber",
                self.serial_number,
            )
            # The setpoint did not take. Drop the optimistic local target so the
            # soak is not waiting on a number the printer rejected.
            self.state.temperatures["chamber_target"] = 0.0
            self.state.temperatures.pop("_chamber_target_set_time", None)
        elif errno == -4:
            logger.warning(
                "[%s] set_ctt below 40C: chamber control not activated, printer set the target to 0",
                self.serial_number,
            )
            self.state.temperatures["chamber_target"] = 0.0
            self.state.temperatures.pop("_chamber_target_set_time", None)
        else:
            logger.warning("[%s] set_ctt returned errno=%s", self.serial_number, errno)

    def _apply_series_calibration_clamps(self) -> None:
        """BS's two hardcoded overrides, applied after every bitfield read.

        ``DeviceManager.cpp``, at BOTH parse sites (``parse_home_flag`` and the
        ``fun`` parse), with Bambu's own comment::

            if (is_series_o()) is_support_flow_calibration = false;
                // todo: Temp modification due to incorrect machine push message for H2D
            if (is_series_p()) is_support_pa_calibration = false;
                // todo: Temp modification due to incorrect machine push message for P

        This is **firmware Bambu knows is lying**: the machine advertises a
        capability it does not have, and BS refuses to believe the bit. A
        data-driven port misses these by construction, which is why they sit
        here rather than in the config layer — the config is right, the *printer*
        is wrong.

        ⚠️ The series comes from ``printer_series`` in the mirrored config, not
        from a model guess: the X2D reports ``series_x1``, so the O-clamp covers
        the H2 family only. Getting that from a name would have caught X2D too.

        Kept as its own method because it must run after **each** source — BS
        clamps at both parse sites, and a later source that skipped the clamp
        would silently re-enable what the earlier one refused.
        """
        # Local import, matching how this file reaches every other util module
        # (printer_models is imported the same way) — keeps the import graph
        # acyclic without anyone having to check.
        from backend.app.utils.printer_configs import printer_series

        series = printer_series(self.model)
        if series == "series_o":
            self.state.is_support_auto_flow_calibration = False
        elif series == "series_p1p":
            self.state.is_support_pa_calibration = False

    def _is_journal_tray(self, tn: int) -> bool:
        """Trays the tray-change log accepts. 255 is ALWAYS out.

        ⚠️ Tried and reverted (2026-08-23): accepting 255 on machines whose
        vt_tray lists a second external (H2-gen). Two failure modes, one
        measured live: at print start nothing is loaded yet, so tray_now=255
        means "unloaded" and the seed journaled a phantom external-2 START on
        an X2D — freezing the spool assigned at (255,1) instead of the AMS
        tray's; and every colour change passes through a transitional 255
        (unload-first, documented at the tray_now parser), so multicolour
        prints would log phantom segments. A genuine ext-2 print is still
        attributed by the completion-time vt_tray fallback in usage_tracker.
        """
        return self.tray_layout().is_journal_tray(tn)

    def _direct_rack_tray(self, raw: int, current: int) -> int:
        """A direct rack's bare ``tray_now`` / ``tray_tar`` / ``tray_pre`` as a global id.

        Rack slot ``0 <= k < N`` -> 28 + k / 37 + k by the rack AMS's type
        (upstream's hardware observation: the H3C reports the rack's slot); 255
        is nothing; anything else (254, 247-253, k >= N) names no slot we can
        place and leaves ``current`` — what the ``snow`` said — as it was.
        """
        if raw == 255:
            return 255
        resolved = self.tray_layout().raw_slot_to_global(raw)
        return current if resolved is None else resolved

    def _external_feed_tray(self, tray_now: int) -> int:
        """The tray a single-nozzle print really feeds from, given the reported ``tray_now`` (#1822).

        H2S and A2L firmware report an AMS slot (typically 0) as ``tray_now``
        while the external spool feeds, even on an A2L without any AMS. When the
        print's captured ``ams_mapping`` maps every filament to the external
        spool (254 as the capture resolves it from ``ams_mapping2``, or -1 when
        the command carried none), the slot can only be the external spool: 254.
        Mixed and AMS-only mappings, prints without a captured mapping, two
        nozzles and a direct rack keep the firmware's value.
        """
        captured = self._captured_ams_mapping
        if (
            not self.direct_rack
            and not self._is_dual_nozzle
            and 0 <= tray_now <= 3
            and captured
            and all(s in (-1, 254, 255) for s in captured)
        ):
            return 254
        return tray_now

    def apply_external_feed(self) -> None:
        """The external-feed rule on the ``tray_now`` already stored (upstream #3832).

        The rule otherwise runs only when a frame carries ``tray_now``, and the
        printer sends it only when it changes. At a print start the mapping is
        captured after the last ``tray_now`` frame, so the stored value can be
        the idle slot from before it: seeding the tray log from it put every
        layer until the next ``tray_now`` frame on that slot.
        """
        if self._external_feed_tray(self._reported_tray_now) != 254 or self.state.tray_now == 254:
            return
        logger.info(
            "[%s] tray_now %s -> 254: the print maps only to the external spool (reported slot %s)",
            self.serial_number,
            self.state.tray_now,
            self._reported_tray_now,
        )
        self.state.tray_now = 254
        self.state.last_loaded_tray = 254

    def _direct_rack_fed_ams_tray(self, raw: int) -> int | None:
        """The regular AMS / AMS-HT tray a direct rack's bare ``tray_now`` slot names, else None (upstream #3906).

        An AMS plugged into one of the AMS 3H's inputs reports its slot as the same
        bare number as the rack's own. The toolhead's ``snow`` names the unit; one
        from an earlier frame counts only while its slot is this one. None leaves
        the slot on the rack.
        """
        snow = self._direct_rack_snow_tray
        layout = self.tray_layout()
        if snow is None or snow == 255 or layout.rack_slot(snow) is not None or layout.is_external(snow):
            return None
        return snow if layout.slot_key(snow)[1] == raw else None

    def _direct_rack_runout_tray(self, raw: int, current: int) -> int:
        """A direct rack's bare ``tray_tar`` / ``tray_pre`` as a global id (``_direct_rack_tray``).

        With a regular AMS on a rack input, its slots 0-3 are bare numbers of the
        rack's too: the print's live ``mapping`` names the one it uses, else the
        slot is not placed (-1, which the runout guidance reads as "check the
        printer") rather than put on the rack (upstream #3906).
        """
        layout = self.tray_layout()
        rack_tray = layout.raw_slot_to_global(raw)
        regular_beside = any(not is_zmulti(kind) and not is_ams_ht_id(uid) for uid, kind in layout.units)
        if rack_tray is None or not regular_beside or not 0 <= raw <= 3:
            return self._direct_rack_tray(raw, current)
        mapping = self.state.raw_data.get("mapping")
        mapped = {layout.decode_wire_slot(value) for value in mapping} if isinstance(mapping, list) else set()
        candidates = {
            tray
            for tray in mapped
            if tray is not None
            and tray != 255
            and layout.rack_slot(tray) is None
            and not layout.is_external(tray)
            and layout.slot_key(tray)[1] == raw
        }
        if rack_tray in mapped:
            candidates.add(rack_tray)
        return candidates.pop() if len(candidates) == 1 else -1

    def _empty_ams_trays(self) -> frozenset[int]:
        """Global ids of the AMS slots the merged state shows with no filament right now.

        The stale-tray clearing in the AMS parser injects blank content fields the moment a
        slot's state says "not loaded", so an emptied slot is a tray dict with a blank
        ``tray_type``. A tray we cannot find is NOT empty — absence of data must not read as
        absence of filament. Read for every slot at once, so a held observation can carry it
        to its replay.
        """
        ams_raw = (self.state.raw_data or {}).get("ams") or {}
        ams_list = ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw
        empty: set[int] = set()
        layout = self.tray_layout()
        for unit in ams_list if isinstance(ams_list, list) else []:
            if not isinstance(unit, dict):
                continue
            try:
                unit_id = int(unit.get("id", 0))
            except (TypeError, ValueError):
                continue
            for tray in unit.get("tray", []):
                if not isinstance(tray, dict):
                    continue
                try:
                    tray_id = int(tray.get("id", 0))
                except (TypeError, ValueError):
                    continue
                if not str(tray.get("tray_type", "") or "").strip():
                    empty.add(layout.global_tray_id(unit_id, tray_id))
        return frozenset(empty)

    def _journal_is_held(self) -> bool:
        if self._journal_held is None:
            return not self._was_running
        return self._journal_held

    def _observe_journal_tray(self, tn: int, layer: int | None) -> None:
        """A tray report of a print: journaled now, or held for the joined print's seed.

        ``layer`` is the reporting packet's own; a packet without one was sent on the layer
        already reported. A held report before any layer at all keeps None: the replay
        resolves it without ever running backwards.
        """
        if layer is None and (self.state.layer_num or self.state.total_layers):
            layer = self.state.layer_num
        with self._journal_lock:
            if self._journal_is_held():
                if not self._journal_pending or self._journal_pending[-1][0] != tn:
                    self._journal_pending.append((tn, layer, self._empty_ams_trays(), self._journal_held_seq))
                    self._journal_held_seq += 1
                    if len(self._journal_pending) > _JOURNAL_PENDING_LIMIT:
                        lost = self._journal_pending[:-_JOURNAL_PENDING_LIMIT]
                        del self._journal_pending[:-_JOURNAL_PENDING_LIMIT]
                        if self._journal_lost_from is None:
                            # Unknown from the first report lost (from the print's start when it carried none).
                            self._journal_lost_from = lost[0][1] if lost[0][1] is not None else 0
                            logger.warning(
                                "[%s] More tray reports held than kept while the journal waits for its seed; "
                                "the feed is unknown from layer %d",
                                self.serial_number,
                                self._journal_lost_from,
                            )
                # Bookkeeping only (the "survives the end-of-print retract" fallback): the
                # seed puts the journal's own origin back before anything is replayed.
                self.state.last_loaded_tray = tn
                return
            self._apply_journal_tray(tn, self.state.layer_num if layer is None else layer, self._empty_ams_trays())

    def _apply_journal_tray(self, tn: int, layer: int, empty: frozenset[int], *, of_this_print: bool = False) -> None:
        """One tray observation against the print's chronology and the tail latch.

        Log tray changes for mid-print usage splitting. Gated on the print-lifecycle
        flags (``_was_running`` set on first RUNNING / new print, ``_completion_triggered``
        set when on_print_complete fires) instead of ``state in ("RUNNING", "PAUSE")`` —
        P2S firmware briefly transitions out of RUNNING during AMS auto-fallback (#957), so
        a literal-string gate misses the switch and the usage tracker double-credits at
        completion. Dedup keys on the LOG TAIL as well: a restored log can already carry the
        current tray — appending again would hand the completion split a same-tray
        duplicate whose second segment it silently drops.
        """
        log_tail = self.state.tray_change_log[-1][0] if self.state.tray_change_log else None
        origin = self.state.last_loaded_tray
        running = of_this_print or (self._was_running and not self._completion_triggered)
        layout = self.tray_layout()
        external_now = layout.is_external(tn)
        if origin == UNKNOWN_FEED and external_now and self._tail_origin is None:
            # The feed is unknown: a sentinel proves neither a tail of some tray nor an
            # external reel. It stays unknown until a tray is seen.
            return
        changed = tn != origin and tn != log_tail and running
        after_gap = self._journal_after_gap
        if running:
            self._journal_after_gap = False
        if self._tail_origin is not None:
            if external_now:
                # Still the tail, whatever the slot reads now: a reel put back in (or our own
                # ams_filament_setting echoing a type) is in the slot, not in the nozzle.
                logger.debug(
                    "[%s] tray_now=%d - runout tail of tray %d continues", self.serial_number, tn, self._tail_origin
                )
                return
            latched, self._tail_origin = self._tail_origin, None
            self._last_tail_suppressed = None
            if tn == latched:
                logger.info(
                    "[%s] Feed came back to tray %d at layer %d - end of its tail", self.serial_number, tn, layer
                )
                if running:
                    self._journal_fact("feed_return", latched, layer, after_gap)
            # Another AMS tray: the backup took over — the ordinary tray change below says so.
        elif (
            changed
            and external_now
            and origin is not None
            and origin >= 0
            and not layout.is_external(origin)
            and origin in empty
        ):
            # Runout tail, not a tray change (X2D, 2026-08-23): when an AMS slot runs dry the
            # firmware flips the nozzle's source to its external id and keeps printing the
            # filament still in the feed tube — that filament is the emptied reel's, and one
            # nozzle cannot combine AMS and external in a single job. The discriminator is
            # the source slot itself: emptied means tail; still loaded means a genuine
            # dual-nozzle switch to the other nozzle's external, which logs normally below.
            # last_loaded_tray deliberately stays on the origin, and the latch holds until
            # the feed leaves the sentinel (post-rebuild F-R1).
            self._tail_origin = origin
            self._tail_open_layer = layer
            self._last_tail_suppressed = (tn, origin)
            logger.info(
                "[%s] tray_now=%d with emptied source slot %d - runout tail, not a tray change",
                self.serial_number,
                tn,
                origin,
            )
            self._journal_fact("tail_start", origin, layer, after_gap)
            return
        self._last_tail_suppressed = None
        if changed:
            self.state.tray_change_log.append((tn, layer))
            logger.info("[%s] Tray change during print: tray=%d at layer=%d", self.serial_number, tn, layer)
            self._journal_fact("tray_change", tn, layer, False)
        self.state.last_loaded_tray = tn

    def _report_observation_gap(self, status: dict) -> None:
        """The first status frame after a gap (G03 §H7): the gap goes to the journal before the
        frame's own facts, for the print it was noted in — never by the tray-change path, which
        takes the newest printing archive whatever print it is."""
        with self._journal_lock:
            gap, self._observation_gap = self._observation_gap, None
        if gap is None or not self.on_observation_gap:
            return
        layer = _packet_layer(status)
        generation, subtask_id = gap
        self.on_observation_gap(generation, subtask_id, self.state.layer_num if layer is None else layer)

    def journal_generation(self) -> int:
        """The print this client's journal currently belongs to (see ``seed_usage_journal``)."""
        with self._journal_lock:
            return self._journal_generation

    def request_inflight_recovery(self, generation: int) -> bool:
        """A durable publication outlived its callback; let a current frame recover it."""
        with self._journal_lock:
            if generation != self._journal_generation or self.state.state in ("IDLE", "FINISH", "FAILED"):
                return False
            self._inflight_recovery_pending = True
            self._inflight_recovery_scheduled = False
            return True

    def journal_held(self) -> bool:
        """A joined print is running and its journal waits for the restart seed."""
        with self._journal_lock:
            return self._journal_held is True

    def note_held_binding_change(
        self,
        generation: int,
        tray: int,
        outgoing: tuple,
        incoming: tuple | None = None,
        stamp: int | None = None,
    ) -> bool:
        """An assignment rewrites ``tray``'s binding while this print's journal waits for its seed.

        ``outgoing`` is the binding it replaces and ``incoming`` the one it writes, when the writer
        says (``(spool_id, spoolman_spool_id)``, opaque here; None: the seed's snapshot names it).
        ``stamp`` — the writer's stamp of those bindings (opaque; see ``ReplayBatch``).
        Recorded with how many held reports had arrived, so the replay knows which came before.
        Refused (False) for another print or a journal no longer held.
        """
        with self._journal_lock:
            if generation != self._journal_generation or self._journal_held is not True:
                return False
            layer = self.state.layer_num if (self.state.layer_num or self.state.total_layers) else None
            self._held_changes.setdefault(tray, []).append(
                (
                    self._journal_held_seq,
                    tuple(outgoing),
                    tuple(incoming) if incoming is not None else None,
                    layer,
                    stamp,
                )
            )
            return True

    def state_feed_unknown_from(self, generation: int, layer: int) -> bool:
        """The journal could not write this print's restart replay (post-rebuild F4): what the
        replay observed from ``layer`` is no longer known. The chronology keeps what came before
        and states the feed unknown from there; the next tray report starts afresh. Refused for
        another print."""
        with self._journal_lock:
            if generation != self._journal_generation:
                return False
            log = [tuple(entry) for entry in self.state.tray_change_log if entry[1] < layer]
            log.append((UNKNOWN_FEED, layer))
            self.state.tray_change_log = log
            self.state.last_loaded_tray = UNKNOWN_FEED
            self._tail_origin = None
            self._last_tail_suppressed = None
            return True

    def take_replay_batches(self) -> list[ReplayBatch]:
        """Hand over the replays this client built that nobody has taken yet (post-rebuild F3)."""
        with self._journal_lock:
            batches, self._replay_batches = self._replay_batches, []
            return batches

    def _forget_held_order(self) -> None:
        self._journal_held_seq = 0
        self._held_changes = {}
        self._replaying_seq = None

    def _seed_binding(self, tray: int) -> tuple | None:
        """The binding the seed's snapshot gives ``tray`` (unbound when the snapshot lacks it),
        or None when the seed came without one."""
        if self._replay_bindings is None:
            return None
        return tuple(self._replay_bindings.get(tray, (None, None)))

    def _identity_at(self, tray: int, seq: int) -> tuple | None:
        """The reel bound to ``tray`` when held report ``seq`` arrived: the one the first change
        after it replaced; else the one the last change before it put in; else the snapshot's."""
        put_in = None
        for seen, outgoing, incoming, _layer, _stamp in self._held_changes.get(tray, ()):
            if seen > seq:
                return outgoing
            put_in = incoming
        return put_in if put_in is not None else self._seed_binding(tray)

    def _journal_fact(self, kind: str, tray: int, layer: int, after_gap: bool, ids=_UNNAMED) -> None:
        """One journal fact: into the replay's batch while the seed replays — named with the reel
        of its moment — else to main's callback, which journals it with the binding then."""
        if self._replay_facts is not None:
            if ids is _UNNAMED:
                ids = (
                    self._identity_at(tray, self._replaying_seq)
                    if self._replaying_seq is not None
                    else self._seed_binding(tray)
                )
            self._replay_facts.append(ReplayFact(kind, tray, layer, after_gap, ids))
            return
        if kind == "tray_change":
            if self.on_tray_change:
                self.on_tray_change(tray, layer)
        elif self.on_feed_event:
            self.on_feed_event(kind, tray, layer, after_gap)

    def _emit_held_changes(self, due: list, of_this_print: bool, unknown_layer: int) -> None:
        """Held binding changes, in their place among the replayed reports: each names the reel it
        put in — the writer's own word, else the reel the next change replaced, else the seed's
        snapshot. A change made before any layer was reported takes ``unknown_layer`` — the next
        layer a report observed, as a held report's own would — never a later one run backwards."""
        if not (of_this_print or (self._was_running and not self._completion_triggered)):
            return
        for tray, index in due:
            changes = self._held_changes[tray]
            _seen, _outgoing, incoming, layer, _stamp = changes[index]
            if incoming is None:
                incoming = changes[index + 1][1] if index + 1 < len(changes) else self._seed_binding(tray)
            self._journal_fact("held_assignment", tray, unknown_layer if layer is None else layer, False, ids=incoming)

    def open_tail(self) -> tuple[int, int] | None:
        """``(origin tray, opening layer)`` of the runout tail being fed now, or None.

        None also while a joined print waits for its seed: nothing is proven then.
        """
        with self._journal_lock:
            if self._journal_is_held() or self._tail_origin is None:
                return None
            return self._tail_origin, self._tail_open_layer

    def seed_usage_journal(
        self,
        generation: int,
        *,
        log: list,
        last_loaded_tray: int,
        tail_origin: int | None,
        tail_open_layer: int = 0,
        bindings: dict | None = None,
        bindings_stamp: int | None = None,
    ) -> bool:
        """Give a joined print its chronology and open tail back, then replay what was held.

        Called by main.py once the journal was read back (restart recovery), under the journal
        lock, with ``bindings`` — every tray's ``(spool_id, spoolman_spool_id)`` read under that
        lock — and their ``bindings_stamp`` (opaque; see ``ReplayBatch``). Refused — and nothing replayed — when the seed names another print than the one
        now held, or the print is no longer held (it started anew under this client). The held
        observations are processed in arrival order, the one in the packet that started the
        recovery included; the first of them may close an open tail as a return after the gap.
        What they journal becomes one ``ReplayBatch`` (``take_replay_batches``).
        """
        with self._journal_lock:
            if generation != self._journal_generation or self._journal_held is not True:
                return False
            self.state.tray_change_log = [tuple(entry) for entry in log]
            self.state.last_loaded_tray = last_loaded_tray
            self._tail_origin = tail_origin
            self._tail_open_layer = tail_open_layer
            self._last_tail_suppressed = (254, tail_origin) if tail_origin is not None else None
            self._journal_held = False
            self._journal_after_gap = True
            pending, self._journal_pending = self._journal_pending, []
            self._replay_held(pending, bindings=bindings, bindings_stamp=bindings_stamp)
            if self._runout_seeded:
                self._inflight_recovery_pending = False
            return True

    def abandon_journal_hold(
        self, generation: int, *, bindings: dict | None = None, bindings_stamp: int | None = None
    ) -> bool:
        """End the hold of a joined print whose restart seed never came (it failed for good).

        Nothing from before the restart could be read back, so the feed is stated unknown from
        the print's start until the first held report; the held reports are then journaled in
        order — or, when none was held, the feed the printer names now — and what follows is
        observed live. Refused for another print or one already seeded.
        """
        with self._journal_lock:
            if generation != self._journal_generation or self._journal_held is not True:
                return False
            self.state.tray_change_log = []
            self._tail_origin = None
            self._last_tail_suppressed = None
            self._journal_held = False
            self._journal_after_gap = True
            self._journal_lost_from = 0
            pending, self._journal_pending = self._journal_pending, []
            if not pending and self._is_journal_tray(self.state.tray_now):
                pending = [(self.state.tray_now, self.state.layer_num, self._empty_ams_trays(), self._journal_held_seq)]
                self._journal_held_seq += 1
            logger.warning(
                "[%s] The usage journal of this print was never seeded; its feed is unknown before layer %s",
                self.serial_number,
                pending[0][1] if pending else "now",
            )
            # A print that already completed is still the print these reports belong to: the
            # completion releases an unseeded hold before it reads the chronology.
            self._replay_held(pending, of_this_print=True, bindings=bindings, bindings_stamp=bindings_stamp)
            if self._runout_seeded:
                self._inflight_recovery_pending = False
            return True

    def _replay_held(
        self,
        pending: list,
        *,
        of_this_print: bool = False,
        bindings: dict | None = None,
        bindings_stamp: int | None = None,
    ) -> None:
        """Journal the held tray reports in arrival order; the caller holds ``_journal_lock``.

        Reports the hold lost to its bound are stated first, as a feed unknown from the first
        lost layer — never earlier than the chronology it follows, never folded into it.
        ``of_this_print``: journal them even though the print's completion already fired. What
        they journal is one ``ReplayBatch`` of facts named with the reel of their moment
        (``bindings``: the seed's snapshot), queued for the journal to take and write whole.
        """
        self._replay_bindings = dict(bindings) if bindings is not None else None
        # Every source a fact's ids may come from: the snapshot and each held change.
        stamps = [bindings_stamp] if bindings is not None else []
        stamps += [row[4] for rows in self._held_changes.values() for row in rows]
        self._replay_facts = []
        try:
            if of_this_print or (self._was_running and not self._completion_triggered):
                # The gap is a fact of its own (G03 §H7), first in the batch: the batch goes out
                # even when nothing else was held. It is the gap a pending flag would report.
                self._observation_gap = None
                seen_again = next((known for _tn, known, _e, _s in pending if known is not None), None)
                self._journal_fact(
                    "observation_gap",
                    None,
                    self.state.layer_num if seen_again is None else seen_again,
                    True,
                    ids=(None, None),
                )
            if self._journal_lost_from is not None:
                lost_from, self._journal_lost_from = self._journal_lost_from, None
                if self.state.tray_change_log:
                    lost_from = max(lost_from, self.state.tray_change_log[-1][1])
                if of_this_print or (self._was_running and not self._completion_triggered):
                    # What fed from here, and whether a tail ran on, nobody saw.
                    self._tail_origin = None
                    self._last_tail_suppressed = None
                    self.state.tray_change_log.append((UNKNOWN_FEED, lost_from))
                    self.state.last_loaded_tray = UNKNOWN_FEED
                    self._journal_fact("tray_change", UNKNOWN_FEED, lost_from, False)
                self._journal_after_gap = True
            # The binding changes in arrival order, each due before the first report it preceded.
            changes = sorted(
                (
                    (seen, tray, index)
                    for tray, rows in self._held_changes.items()
                    for index, (seen, *_change) in enumerate(rows)
                ),
            )
            for index, (tn, layer, empty, seq) in enumerate(pending):
                due = [(tray, i) for seen, tray, i in changes if seen <= seq]
                changes = [change for change in changes if change[0] > seq]
                if due:
                    known = next((known for _tn, known, _e, _s in pending[index:] if known is not None), None)
                    self._emit_held_changes(due, of_this_print, self.state.layer_num if known is None else known)
                if layer is None:
                    # Seen before any layer was reported: its boundary is the next one observed
                    # (never a later fact's layer run backwards), recorded as a gap boundary.
                    later = next((known for _tn, known, _e, _s in pending[index + 1 :] if known is not None), None)
                    layer = self.state.layer_num if later is None else later
                    self._journal_after_gap = True
                self._replaying_seq = seq
                self._apply_journal_tray(tn, layer, empty, of_this_print=of_this_print)
            self._replaying_seq = None
            self._emit_held_changes([(tray, i) for _seen, tray, i in changes], of_this_print, self.state.layer_num)
        finally:
            facts, self._replay_facts = self._replay_facts, None
            self._replaying_seq = None
            self._replay_bindings = None
            self._held_changes = {}
            if facts:
                self._replay_batches.append(
                    ReplayBatch(
                        self._journal_generation,
                        self.state.subtask_id or None,
                        tuple(facts),
                        bindings_stamp=_smallest_stamp(stamps),
                    )
                )

    def _ams_unit_ids(self) -> list[int]:
        """Ids of the AMS units currently present, from merged state."""
        ams_raw = (self.state.raw_data or {}).get("ams") or {}
        ams_list = ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw
        ids = []
        for unit in ams_list if isinstance(ams_list, list) else []:
            if isinstance(unit, dict):
                try:
                    ids.append(int(unit.get("id", 0)))
                except (TypeError, ValueError):
                    continue
        return ids

    def _current_tray_uuid(self, global_tray_id: int) -> str:
        """The tray's RFID uuid as currently merged, or empty string."""
        raw = self.state.raw_data or {}
        layout = self.tray_layout()
        if layout.is_external(global_tray_id):
            for vt in raw.get("vt_tray") or []:
                if isinstance(vt, dict) and int(vt.get("id", 254)) == global_tray_id:
                    return str(vt.get("tray_uuid", "") or "")
            return ""
        ams_raw = raw.get("ams") or {}
        ams_list = ams_raw.get("ams", []) if isinstance(ams_raw, dict) else ams_raw
        for unit in ams_list if isinstance(ams_list, list) else []:
            if not isinstance(unit, dict):
                continue
            unit_id = int(unit.get("id", 0))
            for tray in unit.get("tray", []):
                if not isinstance(tray, dict):
                    continue
                tray_id = int(tray.get("id", 0))
                gid = layout.global_tray_id(unit_id, tray_id)
                if gid == global_tray_id:
                    return str(tray.get("tray_uuid", "") or "")
        return ""

    def _vt_tray_ids(self) -> list[int]:
        """Global ids (254/255) of the external feeds this machine exposes."""
        ids = []
        for vt in (self.state.raw_data or {}).get("vt_tray") or []:
            if isinstance(vt, dict):
                try:
                    ids.append(int(vt.get("id", 254)))
                except (TypeError, ValueError):
                    continue
        return ids

    def _resolve_runout_tray(self, match) -> int | None:
        """Global tray id for a runout signal — or None rather than a guess.

        A spool whose slot was guessed is never zeroed, so ambiguity resolves
        to None (the event is journaled timeline-only). Every number goes
        through the printer's ``TrayLayout`` (N01 stage D §7).
        """
        layout = self.tray_layout()
        if match.scope == "rack_slot":
            # A direct rack's AMS 3H / 3P slot k (module 2A): its global tray, only on a rack
            # that has the slot.
            rack = layout.rack_unit if layout.direct_rack else None
            if rack is None or match.slot_in_unit is None or not 0 <= match.slot_in_unit < layout.slot_limit(rack[0]):
                return None
            return layout.global_tray_id(rack[0], match.slot_in_unit)
        if match.scope == "external" and layout.direct_rack:
            # The unit byte IS the input id there (07Fx, PrintTool 256 - x). A code that names no
            # source ("the filament specified in the slicer has been used up") is never pinned
            # on PrintTool 1's input.
            if match.names_source and match.external_tray is not None and layout.external_in_rack(match.external_tray):
                return match.external_tray
            return None
        if match.scope == "external":
            # The code's FE/FF nibble names WHICH external only on machines
            # that have two (H2 left/right). Measured live on an A1 mini
            # 2026-08-23: it emits the generic 07FF8011 print_error for its
            # single holder alongside its own 12FF2000 hms code — so the
            # answer is clamped to the externals the machine actually exposes,
            # and both codes dedup into one event.
            vt_ids = self._vt_tray_ids()
            if match.external_tray in vt_ids or not vt_ids:
                return match.external_tray
            if len(vt_ids) == 1:
                return vt_ids[0]
            return match.external_tray
        tn = self.state.tray_now
        if match.scope == "ams_slot":
            # The code names its unit and slot (07uu_2k: "AMS B Slot 4"; 18uu_20: AMS-HT; 12uu_2k:
            # AMS Lite): that tray, when the printer lists the unit and the unit has the slot. A
            # unit it does not list is no other unit's slot (acceptance R1-01).
            trays = {
                layout.global_tray_id(u, match.slot_in_unit)
                for u in self._runout_units(match.unit)
                if match.slot_in_unit is not None and 0 <= match.slot_in_unit < layout.slot_limit(u)
            }
            if len(trays) == 1:
                return next(iter(trays))
            return tn if tn in trays else None
        # ams_unit / generic scope: only a currently-loaded physical tray is
        # trustworthy — the tray-change log gate's set (``TrayLayout.is_journal_tray``),
        # a direct rack's slots and inputs included. A code that names its unit takes the
        # loaded tray only when it is a tray of that unit (the 8-char twin 070u8011 included,
        # acceptance R1-02).
        if isinstance(tn, int) and layout.is_journal_tray(tn):
            if match.unit is not None and layout.slot_key(tn)[0] not in self._runout_units(match.unit):
                return None
            return tn
        return None

    def _runout_units(self, code_unit: int | None) -> list[int]:
        """The listed units a runout code's unit byte can mean — none when it names none.

        The unit itself when the printer lists it. On the A2L unit 0 can also be its AMS Lite: the
        firmware numbers the Lite three ways (physical 16, tray bits at 6, ``tray_now`` local) and
        no log shows which its HMS codes carry, so the Lite is a candidate too. One candidate is
        the reading the resolver gave before codes named their unit; with two, the loaded tray
        decides.
        """
        if code_unit is None:
            return []
        units = self._ams_unit_ids()
        found = [code_unit] if code_unit in units else []
        if code_unit == 0 and self._has_a2l_am_unit and A2L_LITE_NORMALIZED_AMS_ID in units:
            found.append(A2L_LITE_NORMALIZED_AMS_ID)
        return found

    def seed_runout_fired(self, already_fired: dict[int | None, str]) -> None:
        """Arm the runout detector with what this print's journal already holds.

        Called on restart-recovery, when a client is created for a print that
        was already running. Each entry is a tray whose runout this print has
        already recorded, so the still-active HMS status behind it is a replay,
        not a second reel. Entries never overwrite what this client has seen
        itself, and the normal re-arm still drops a tray the moment its code
        clears — so a genuine second episode is unaffected.
        """
        for tray, kind in already_fired.items():
            self._runout_fired.setdefault(tray, kind)
        self._runout_seeded = True
        if self._journal_held is False:
            self._inflight_recovery_pending = False

    def _detect_runout_signals(self) -> None:
        """Scan active error codes for the runout family and fire events once.

        Classify full ecodes (``classify_runout_ecode``): the short
        MMMM_EEEE form collapses runout vs jam on the A1 mini holder. A generic
        runout needs positive feed facts to identify an external source. Fires
        ``on_usage_event("runout", kind, tray, layer)`` once per tray per
        print; a pause-kind may upgrade to autoswitch exactly once (the AMS
        backup took over mid-purge).
        """
        if not (self._was_running and not self._completion_triggered):
            return
        if not self.on_usage_event:
            return
        # Right after a reconnect the state is not populated yet — layer 0
        # with no total_layers means "we know nothing", and a boundary at
        # layer 0 would hand the whole print to the post-runout segment
        # (observed live 2026-08-23: a leftover HMS fired at layer 0 while the
        # print was actually at 548). The HMS repeats every push, so waiting
        # for a populated state only delays the fire, never loses it.
        if (self.state.layer_num or 0) == 0 and (self.state.total_layers or 0) == 0:
            return
        # Same reasoning, one step earlier: until the journal has been read back
        # into this client, we cannot tell a NEW runout from the one this print
        # already recorded — and this status repeats on every push, so holding
        # fire only delays it. Firing unseeded put a phantom second episode into
        # a running print once the operator had closed the first one.
        if not self._runout_seeded:
            return
        from backend.app.services.hms_errors import classify_runout_ecode

        active_runout_trays: set[int | None] = set()
        found = []
        for err in self.state.hms_errors or []:
            match = classify_runout_ecode(getattr(err, "full_code", "") or "")
            if match is None:
                continue
            # 03008004 says filament ran out, but does not identify its source.
            # A single-nozzle machine with a positively observed absent AMS,
            # exactly one reported external holder and that feed loaded has
            # no competing source. Reuse the connection-scoped feed reader:
            # an absent AMS field or a virtual tray alone is not that proof.
            feed = self.state.feed_telemetry
            if (
                err.full_code == "03008004"
                and not self._is_dual_nozzle
                and self.state.tray_now == 254
                and feed.ams_known
                and not feed.ams_present
                and feed.external_known
                and set(feed.external) == {254}
            ):
                match = replace(match, kind="external", scope="external", external_tray=254)
            found.append((err, match, self._resolve_runout_tray(match)))
        # Within one pass the matches with a tray go first; the stable sort keeps hms[] before print_error for each
        # tray. A trayless confirming code (a unit's 7000_0002_0007, a twin) listed before its slot code would open a
        # row and a notification of its own; after it, record_runout folds it into the slot's open episode.
        found.sort(key=lambda item: item[2] is None)
        for err, match, tray in found:
            active_runout_trays.add(tray)
            fired = self._runout_fired.get(tray)
            if fired is None:
                self._runout_fired[tray] = match.kind
                if tray is not None:
                    self._runout_watch[tray] = self._current_tray_uuid(tray)
                logger.info(
                    "[%s] Filament runout (%s) tray=%s at layer %d [%s]",
                    self.serial_number,
                    match.kind,
                    tray,
                    self.state.layer_num,
                    err.full_code,
                )
                self.on_usage_event("runout", match.kind, tray, self.state.layer_num)
            elif match.kind == "autoswitch" and fired != "autoswitch" and not match.transitional:
                self._runout_fired[tray] = "autoswitch"
                self.on_usage_event("runout", "autoswitch", tray, self.state.layer_num)
            elif fired == "ambiguous" and match.kind != "ambiguous" and not match.transitional:
                # A later diagnosis or positive feed evidence established the
                # definite kind while the pause is still active — it owns the
                # episode; record_runout upgrades the row in place.
                self._runout_fired[tray] = match.kind
                self.on_usage_event("runout", match.kind, tray, self.state.layer_num)

        # Re-arm once an episode ends: when no runout-family code for a tray
        # is active any more (the user reloaded and resumed, or the backup
        # swap completed), the NEXT runout of the same tray is a new episode
        # and must fire again — two short reels in one long print are real
        # (measured live 2026-08-23: the second emulation was swallowed).
        # None-tray (ambiguous) entries stay until print end — generic codes
        # cannot be matched back to a tray.
        for tray in list(self._runout_fired):
            if tray is not None and tray not in active_runout_trays:
                del self._runout_fired[tray]

    def _check_spool_loaded(self) -> None:
        """One-shot replacement detection for trays that ran out.

        A valid tray_uuid different from the one seen at runout means a new
        spool is in the slot — the journal's segment from this layer belongs
        to it. Resume without a change fires nothing (the same spool, or a
        splice, keeps feeding and the zero correction self-consistently lands
        it at label_weight).
        """
        if not self._runout_watch or not self.on_usage_event:
            return
        for tray, old_uuid in list(self._runout_watch.items()):
            current = self._current_tray_uuid(tray)
            if current and set(current) != {"0"} and current != old_uuid:
                del self._runout_watch[tray]
                logger.info("[%s] Replacement spool detected in tray %d (uuid changed)", self.serial_number, tray)
                self.on_usage_event("spool_loaded", None, tray, self.state.layer_num)

    def _apply_mqtt_verify_state(self, verify_failed: bool) -> None:
        """Reconcile ``developer_mode`` with the printer's own verdict on our commands.

        :data:`HMS_MQTT_VERIFY_FAILED` is the only *direct* evidence we ever get
        that control commands are being refused, so it outranks the probe in both
        directions:

        * **present** → ``developer_mode`` is definitively False, whatever the
          probe concluded. The probe can only read the response to its own
          ``ams_filament_setting``; on P1 firmware a refusal is reported here
          instead, so the probe answers ENABLED while every print silently dies.
        * **gone again** → drop the HMS-derived False back to unknown and re-arm
          the probe, so a user who enables Developer Mode and restarts the
          printer is not stuck behind a verdict nothing would ever revisit.

        A False that came from the probe itself is left alone — this only ever
        unwinds its own latch.
        """
        if verify_failed:
            if not self._dev_mode_from_hms:
                logger.warning(
                    "[%s] Printer reported HMS %s (MQTT command verification failed): it is "
                    "rejecting control commands, so prints, temperature changes and filament "
                    "loads will be ignored. Enable Developer Mode on the printer and restart it.",
                    self.serial_number,
                    HMS_MQTT_VERIFY_FAILED,
                )
            self._dev_mode_from_hms = True
            self.state.developer_mode = False
            return

        if self._dev_mode_from_hms:
            logger.info(
                "[%s] HMS %s cleared — developer mode is undetermined again, re-probing.",
                self.serial_number,
                HMS_MQTT_VERIFY_FAILED,
            )
            self._dev_mode_from_hms = False
            self.state.developer_mode = None
            self._dev_mode_probed = False
            self._dev_mode_needs_probe = True

    def _request_push_all(self):
        """Request full status update from printer."""
        if self._client:
            message = {"pushing": {"command": "pushall"}}
            self._client.publish(self.topic_publish, json.dumps(message), qos=1)

    def request_version(self) -> bool:
        """Ask the printer for its modules (public: the accessory report's timer); False when not connected."""
        if not self._client or not self.state.connected:
            return False
        self._request_version()
        return True

    def _request_version(self):
        """Request firmware version info from printer; its answer is a module report."""
        if self._client:
            self._version_request_pending = True
            self._sequence_id += 1
            message = {
                "info": {
                    "sequence_id": str(self._sequence_id),
                    "command": "get_version",
                }
            }
            logger.debug("[%s] Requesting firmware version info", self.serial_number)
            self._client.publish(self.topic_publish, json.dumps(message), qos=1)

    def request_status_update(self) -> bool:
        """Request a full status update from the printer (public API).

        Sends both pushall and get_accessories commands to refresh all data
        including nozzle hardware info.

        Returns:
            True if the request was sent, False if not connected.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] request_status_update: not connected", self.serial_number)
            return False
        logger.debug("[%s] Requesting status update (pushall)", self.serial_number)
        self._request_push_all()
        # Note: get_accessories returns stale nozzle data on H2D.
        # The correct nozzle data comes from push_status response.
        return True

    def _request_fitted_kprofile_tables(self) -> None:
        """Ask for the calibration tables of the fitted nozzles, once per connection.

        Nothing used to read them on connect except the blind 0.4 prime below,
        so on a printer with any other nozzle the AMS card's K values and the
        calibration cache waited for somebody to open the Profiles page. H2-series
        trays carry ``cali_idx`` and no ``k``, so their card showed nothing.

        Gated on a diameter being KNOWN, not on the first push: the first push
        does not always carry the nozzle fields, and latching there would spend
        the connection's one attempt on a printer that could not yet say what is
        fitted. Only the fitted diameters are asked for — one request on a
        single-nozzle printer, one per distinct diameter on a dual.
        """
        if self._kprofile_tables_requested or not self.state.connected or not self.on_kprofile_tables_due:
            return
        diameters = list(dict.fromkeys(n.nozzle_diameter for n in self.state.nozzles if n.nozzle_diameter))
        if not diameters:
            return
        self._kprofile_tables_requested = True
        self._kprofile_table_attempts = getattr(self, "_kprofile_table_attempts", 0) + 1
        try:
            self.on_kprofile_tables_due(diameters)
        except Exception as e:  # noqa: BLE001 — never into the push that carried the nozzle
            logger.warning("[%s] on_kprofile_tables_due failed: %s", self.serial_number, e)

    # How many times one connection asks for the fitted nozzles' tables. More
    # than one, because the printer is known to ignore a K-profile request now
    # and then; bounded, because a printer that never answers must not be asked
    # on every status push for as long as it stays connected.
    KPROFILE_TABLE_ATTEMPTS_PER_CONNECTION = 3

    def rearm_fitted_kprofile_tables(self) -> None:
        """A fitted nozzle's table went unanswered: the read is still owed.

        The next push that names a diameter asks again, up to
        ``KPROFILE_TABLE_ATTEMPTS_PER_CONNECTION`` times per connection. Until a
        table is read nothing can match a calibration to its live index, so no
        binder — the pre-print one included — binds anything on that nozzle.
        """
        if getattr(self, "_kprofile_table_attempts", 0) < self.KPROFILE_TABLE_ATTEMPTS_PER_CONNECTION:
            self._kprofile_tables_requested = False

    def _prime_kprofile_request(self):
        """Send a priming K-profile request on connect.

        Bambu printers often ignore the first K-profile request after connection,
        so we send a dummy request on connect to 'prime' the system.
        """
        if self._client:
            self._sequence_id += 1
            command = {
                "print": {
                    "command": "extrusion_cali_get",
                    "filament_id": "",
                    "nozzle_diameter": "0.4",
                    "sequence_id": str(self._sequence_id),
                }
            }
            logger.debug("[%s] Sending K-profile priming request", self.serial_number)
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)

    def connect(self, loop: asyncio.AbstractEventLoop | None = None):
        """Connect to the printer MQTT broker.

        Args:
            loop: The asyncio event loop to use for thread-safe callbacks.
                  If not provided, will try to get the running loop.
        """
        self._loop = loop
        # ⚠️ A live client here is not a harmless overwrite — it is a leak, and
        # an invisible one. The abandoned paho client keeps its network thread,
        # keeps ``on_disconnect`` bound to THIS instance, and reconnects by
        # itself (paho's ``reconnect_on_failure`` defaults to True). So the
        # printer ends up with two sessions under two client ids, both of which
        # log under one serial, while ``disconnect()`` can only ever retire the
        # newer one. Every rebuild then adds another.
        #
        # Measured 2026-08-21: from one instant onward every disconnect was
        # logged TWICE in the same millisecond, per printer, and the fleet only
        # came back after restarting the process.
        #
        # Callers are supposed to retire the old client first and all of them
        # do — but that was a convention, and this is the one place that can
        # enforce it. Loud on purpose: if this fires, a caller has a bug.
        if self._client is not None:
            logger.warning(
                "[%s] connect() called while a client was still live — retiring it first. "
                "This is a caller bug: the abandoned client would keep reconnecting on its own.",
                self.serial_number,
            )
            retire_paho_client(self._client, self.serial_number)
            self._client = None

        BambuMQTTClient._client_instance_counter += 1
        client_id = f"bamdude_{self.serial_number}_{os.getpid()}_{BambuMQTTClient._client_instance_counter}"
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
        )

        # Bambu's broker has racy PUBACK matching with paho's QoS=1 inflight
        # tracking (#1164). The default ceiling of 20 wedges sessions after
        # ~16-20 cumulative commands; lifting it well above any realistic
        # session count keeps QoS=1 working without changing wire-protocol
        # behaviour across printer models (A1, P1S, X1C, H2D, P2S, X2D —
        # all need QoS=1 for reliability). The 0.4.x watchdog reconnect
        # stays as defence-in-depth.
        self._client.max_inflight_messages_set(1000)
        self._tee_publishes(self._client)

        self._client.username_pw_set("bblp", self.access_code)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message
        self._client.on_connect_fail = self._on_connect_fail

        # TLS setup - Bambu uses self-signed certs
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        # Same reasoning as ImplicitFTP_TLS in bambu_ftp.py: create_default_context()
        # inherits its TLS floor from the OpenSSL build instead of declaring one.
        # Every Bambu broker (X1C, H2D on :8883) speaks TLS 1.2 and refuses
        # 1.0/1.1, so this floor is a no-op on the wire and closes the gap on
        # bare-metal installs whose build would otherwise allow TLS 1.0.
        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._client.tls_set_context(ssl_context)

        # Backoff reconnects to avoid tight reconnect loops on unstable brokers.
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)

        # Keepalive: paho sends PINGREQs at this interval, broker considers
        # client dead at 1.5x.  30s is a good balance - fast enough to detect
        # real network loss (45s), not so aggressive that transient hiccups
        # trigger false disconnects.  Stale detection (60s no messages) handles
        # the P1S/P1P firmware bug where the broker stops publishing but the
        # TCP connection stays alive.
        # ⚠️ Cleared here, not in ``__init__``: this object outlives individual
        # connections, and a reason left over from a failure two attempts ago
        # would be read back as the reason for the current one.
        self._last_connect_error = None
        self._connect_started_at = time.time()
        try:
            self._client.connect_async(self.ip_address, self.MQTT_PORT, keepalive=30)
            self._client.loop_start()
        except Exception as exc:
            # A failure before the socket even opens never reaches _on_connect,
            # so it has to be recorded here or the watchdog reports nothing.
            self._last_connect_error = f"{type(exc).__name__}: {exc}"
            logger.warning("[%s] MQTT connect could not be started: %s", self.serial_number, self._last_connect_error)
            raise

    @_routing_locked
    def get_feed_snapshot(self, printer_id: int):
        # Read fresh on every call — a snapshot taken before the printer echoed
        # our push must not be the one a later routing decision is made on.
        from backend.app.services import backup_group_memory
        from backend.app.services.ams_advertised_overlay import entries_for

        return snapshot_from_state(
            printer_id,
            self.model,
            self.state,
            overlay=entries_for(printer_id),
            remembered_groups=backup_group_memory.membership(self.serial_number),
        )

    @_routing_locked
    def start_print(
        self,
        filename: str,
        plate_id: int = 1,
        ams_mapping: list[int] | None = None,
        bed_levelling: str | bool = True,
        flow_cali: str | bool = False,
        layer_inspect: bool = False,
        timelapse: bool = False,
        use_ams: bool = True,
        nozzle_offset_cali: str | bool = False,
        nozzle_mapping: str | None = None,
        nozzle_slot_extruders: str | None = None,
        storage: str = "external",
        file_md5: str = "",
        timelapse_storage: str | None = None,
        submission_id: str | None = None,
        routing_guard=None,
        calibration: bool = False,
        project_slots: int | None = None,
    ):
        """Start a print job on the printer.

        The file should already be uploaded — to the printer's root directory
        over FTP, or into its internal storage over the file tunnel.

        Args (this stage):
            project_slots: the project's slot count of a file with mixed
                filaments (``mixed_filaments.command_slot_count``), ``None``
                for any other file: the command's mapping gets one entry per
                project slot (G01·Н spec §7).
            storage: ``"external"`` (the card, via FTP) or ``"internal"`` (eMMC,
                via the tunnel). Decides the URL scheme, which is **not** one
                form with the medium substituted — see the command below.
            file_md5: digest of the uploaded bytes, used only on the internal
                path. The FTP path has always sent an empty one.
            timelapse_storage: where the recording goes — ``"internal"`` or
                ``"external"``, already resolved against the card's state by
                :func:`~backend.app.utils.timelapse.resolve_storage`. ``None``
                leaves the machine to its own devices, which is what every
                dispatch did before this parameter existed.

        Args:
            filename: Name of the uploaded file
            plate_id: Plate number to print (default 1)
            ams_mapping: List of tray IDs for each filament slot in the 3MF.
                         Global tray ID = (ams_id * 4) + slot_id, external = 254
            timelapse: Record timelapse video
            bed_levelling: Auto bed levelling before print
            flow_cali: Flow/pressure advance calibration
            layer_inspect: First layer AI inspection
            use_ams: Use AMS for automatic filament changes
            nozzle_offset_cali: Run nozzle offset calibration before print
                (dual-nozzle printers only — silently forced off on single-nozzle)
            nozzle_mapping: Opaque JSON string captured from BambuStudio's
                project_file for H2C rack-swap (O1C2) (#1780). When non-null
                AND the printer is dual-nozzle, parsed and injected as the
                ``nozzle_mapping`` array on the dispatched project_file so the
                firmware honours the user's slicer pick instead of falling
                back to "last matching nozzle" auto-pick. Silently ignored on
                single-nozzle printers; fail-open on malformed JSON.

        Note: the ``vibration_cali`` field in the MQTT payload is kept for
        firmware compatibility but hardcoded to False. Upstream Bambu Studio
        also hardcodes it off for every model (per-print vibration calibration
        was removed from the Studio UI); the standalone calibration wizard
        remains the only way to run it.

        Returns True when the start command was published, False/None otherwise
        (not connected, or the printer is already busy — see the run-state guard).
        """
        # Never dispatch project_file to a printer that is not idle (#2598). This
        # is the single publish choke point for every dispatch path — the queue
        # scheduler, a manual start, a webhook, and a Virtual-Printer forwarded
        # job all funnel through here — so one guard covers them all. Firmware
        # rejects a start while busy with 0500_4004 ("Device is busy and cannot
        # start a new task"), and on an A1 mini that error cancels the RUNNING
        # job. IDLE / FINISH / FAILED are valid start targets; only active-print
        # states are refused. Callers treat False here as a DEFER (leave the queue
        # item pending), not a failure.
        from backend.app.services.farm_startup_guard import farm_startup_guard

        # Why a False below published nothing, recorded where it is decided
        # (``printer_manager.start_refusal_reason``): the dispatcher's deferral
        # names it instead of guessing from the printer's state afterwards.
        self.last_start_refusal = None
        farm_startup_guard.require()
        if routing_guard is not None:
            routing_guard.validate(
                self.get_feed_snapshot(routing_guard.plan.printer_id),
                mapping=ams_mapping,
                use_ams=use_ams,
                plate_id=plate_id,
            )
        if self.state.state in _ACTIVE_PRINT_STATES:
            logger.warning(
                "[%s] start_print refused: printer busy (gcode_state=%s) — not publishing project_file for %s",
                self.serial_number,
                self.state.state,
                filename,
            )
            self.last_start_refusal = "printer_busy_at_start"
            return False

        if self._client and self.state.connected:
            # Bambu print command format - matches Bambu Studio's format
            # Build ams_mapping2 from ams_mapping (detailed format with ams_id/slot_id)
            ams_mapping2 = []
            # BambuStudio converts virtual tray IDs (254/255) to -1 in the flat
            # ams_mapping and relies on ams_mapping2 for external spool details.
            # Passing raw 254/255 in the flat array causes H2D firmware to fail
            # with 0700_8012 "Failed to get AMS mapping table".
            flat_ams_mapping = []
            # A direct-connected rack (H3C, P3C): Bambu Studio's own form, one helper
            # (``direct_rack.project_file_entry``) — the rack AMS as {32|33, k}, each
            # PrintTool's input by its own id, 247-253 raw and only 254/255 as -1.
            layout = self.tray_layout()
            if ams_mapping is not None and layout.direct_rack:
                for tray_id in ams_mapping:
                    flat, wire = project_file_entry(
                        int(tray_id) if tray_id is not None else -1, layout, raw_externals=calibration
                    )
                    flat_ams_mapping.append(flat)
                    ams_mapping2.append(wire)
            elif ams_mapping is not None:
                for tray_id in ams_mapping:
                    # Ensure tray_id is an integer (may be string from JSON)
                    tray_id = int(tray_id) if tray_id is not None else -1
                    if tray_id == -1:
                        # Unmapped filament slot
                        flat_ams_mapping.append(-1)
                        ams_mapping2.append({"ams_id": 255, "slot_id": 255})
                    elif tray_id in (EXTERNAL_DEPUTY_ID, EXTERNAL_MAIN_ID):
                        # External/virtual spool: each virtual tray is its own AMS unit
                        # with a single slot (slot 0). BambuStudio convention:
                        #   255 = VIRTUAL_TRAY_MAIN_ID (main/left nozzle)
                        #   254 = VIRTUAL_TRAY_DEPUTY_ID (deputy/right nozzle)
                        # Single-nozzle printers (P1S, A1, X1C, **H2S**) always need ams_id=255.
                        # Only dual-nozzle printers use the actual tray_id (254 for deputy).
                        # Flat mapping must use -1 (firmware doesn't accept raw 254/255).
                        # Source-of-truth is the runtime ``_is_dual_nozzle`` flag set from
                        # device.extruder.info (>=2 entries); model name is the fallback
                        # for the brief window after connect before push data arrives.
                        # Upstream Bambuddy #1386 / commit 96fd4bb7 — H2S shares the H
                        # family's calibration-int format but is single-nozzle, so the
                        # previous classifier that put H2S into the dual-nozzle bucket
                        # silently routed external-spool prints to ams_id=254 and the
                        # firmware rejected the dispatch with ``07FF_8012``.
                        _is_dual_nozzle = self._is_dual_nozzle or (is_dual_nozzle_model(self.model))
                        ext_ams_id = tray_id if _is_dual_nozzle else 255
                        flat_ams_mapping.append(-1)
                        ams_mapping2.append({"ams_id": ext_ams_id, "slot_id": 0})
                    elif tray_id >= AMS_HT_FIRST_ID:
                        # AMS-HT: global tray ID IS the ams_id (single tray per unit)
                        flat_ams_mapping.append(tray_id)
                        ams_mapping2.append({"ams_id": tray_id, "slot_id": 0})
                    elif (_a2l := a2l_lite_wire_ids(regular_slot_key(tray_id)[0], tray_id)) is not None:
                        # A2L AMS-Lite (normalised global 24-27): flat mapping is the
                        # LOCAL slot 0-3 and ams_mapping2 carries {ams_id:16,
                        # slot_id:0-3} — both CONFIRMED against the firmware's own
                        # mapping (flat [1], ams_mapping2 {ams_id:16, slot_id:1}).
                        _wire_ams, _wire_slot, _ = _a2l
                        flat_ams_mapping.append(_wire_slot)
                        ams_mapping2.append({"ams_id": _wire_ams, "slot_id": _wire_slot})
                    else:
                        # Regular AMS tray: Global tray ID = (ams_id * 4) + slot_id
                        ams_id, slot_id = regular_slot_key(tray_id)
                        flat_ams_mapping.append(tray_id)
                        ams_mapping2.append({"ams_id": ams_id, "slot_id": slot_id})

            # Bambu print command format — matches Bambu Studio's format.
            # The calibration/leveling fields (timelapse, bed_leveling,
            # flow_cali, vibration_cali, layer_inspect) are JSON booleans for
            # every model. An earlier revision integer-encoded them for the H2
            # family (H2D/H2S/H2C/X2D) on the belief that H2 firmware required
            # 0/1 — but a BambuStudio request-topic capture from a real H2D
            # sends plain booleans, and the integer encoding made the H2S
            # silently skip flow-dynamics calibration (#1478). use_ams is the
            # one field that genuinely must stay boolean: H2D Pro firmware
            # reads an integer use_ams as a nozzle index (1 = deputy), which is
            # what actually caused the wrong-extruder routing behind #1386.
            # Dual-nozzle gating for AMS-routing / use_ams branches. EXCLUDES
            # H2S (single-nozzle). Source-of-truth is the runtime
            # ``_is_dual_nozzle`` flag set from device.extruder.info (>=2
            # entries); model name is the fallback for the brief window after
            # connect before push data arrives. Upstream Bambuddy #1386.
            is_dual_nozzle = self._is_dual_nozzle or (is_dual_nozzle_model(self.model))

            from backend.app.utils.printer_models import is_nozzle_rack_model

            # Reconcile use_ams against the resolved ams_mapping for single-nozzle
            # printers — the mapping is authoritative about whether this print
            # actually feeds from the AMS. Skip for dual-nozzle printers, where
            # use_ams encodes nozzle routing rather than an AMS on/off flag.
            #
            # Two symmetric corrections:
            # (a) A mapping that resolves a *real* AMS tray (0-253) forces
            #     use_ams=True even if it arrived False. A print sliced against a
            #     Virtual Printer (which advertises no AMS) carries use_ams=false on
            #     its queue item, but at dispatch the AutoQueue colour-matches a real
            #     printer and resolves a real AMS slot; without this the stale False
            #     reaches the printer, which ignores the mapped slot and aborts at
            #     layer 0 on the empty external spool (#2595).
            # (b) Only an *explicit* external/virtual spool (254/255) may downgrade
            #     to use_ams=False (P1S/P1P with no AMS rejects use_ams=True). An
            #     unresolved slot (-1) does NEITHER — treating it as external
            #     silently started the print against an empty feed (#2589). Real tray
            #     0-253, external >=254, unresolved -1 stay distinct so an unresolved
            #     mapping fails loudly (or is recomputed upstream) instead of going
            #     external, and is never force-enabled by (a).
            if ams_mapping and not is_dual_nozzle:
                has_real_tray = any(t is not None and 0 <= int(t) <= 253 for t in ams_mapping)
                all_external = all(t is None or int(t) >= 254 for t in ams_mapping)
                if has_real_tray and not use_ams:
                    use_ams = True
                    logger.info(
                        "[%s] AMS mapping resolved a real slot — setting use_ams=True (#2595)",
                        self.serial_number,
                    )
                elif use_ams and all_external:
                    use_ams = False
                    logger.info(
                        "[%s] All filament slots use external spool — setting use_ams=False",
                        self.serial_number,
                    )

            # No-AMS external spool fix (PR #2 by latsss):
            # On printers without a physical AMS, firmware rejects -1 (unmapped)
            # and 254 (virtual tray) in ams_mapping with 0700_8012 "Failed to get
            # AMS mapping table". Fix: remap -1→0 and omit ams_mapping2 entirely.
            # Dual-nozzle excluded — use_ams controls nozzle routing on those.
            has_ams = (
                self.get_feed_snapshot(routing_guard.plan.printer_id).ams_present
                if routing_guard is not None
                else bool(self.state.raw_data.get("ams"))
            )
            # Never on a direct rack: its inputs are named by ams_mapping2, as Studio sends them.
            no_ams_printer = not use_ams and not is_dual_nozzle and not has_ams and not layout.direct_rack
            if no_ams_printer and flat_ams_mapping:
                flat_ams_mapping = [0 if v == -1 else v for v in flat_ams_mapping]
                logger.info(
                    "[%s] No AMS detected — remapped external spool: ams_mapping=%s, omitting ams_mapping2",
                    self.serial_number,
                    flat_ams_mapping,
                )
            # A file with mixed filaments: Bambu Studio maps every project slot, -1 ({255, 255})
            # for each mix after the physical ones (upstream #3901). Only the command's own lists,
            # after the guard, the use_ams reconciliation and the swap above have read the plan's
            # mapping; never on a printer without an AMS, whose firmware refuses a -1 and which no
            # mix can reach (G01·Н spec §7).
            if ams_mapping is not None and project_slots is not None and not no_ams_printer:
                padded_flat, padded_wire = pad_command_mapping(flat_ams_mapping, ams_mapping2, project_slots)
                if len(padded_flat) != len(flat_ams_mapping):
                    logger.info(
                        "[%s] Mapping padded from %d to %d entries for the file's mixed filaments",
                        self.serial_number,
                        len(flat_ams_mapping),
                        len(padded_flat),
                    )
                flat_ams_mapping, ams_mapping2 = padded_flat, padded_wire

            # Unique submission ID per invocation. Third-party MQTT observers
            # (OctoEverywhere, etc.) were treating every reprint as a continuation
            # of the prior task when project_id/subtask_id/task_id were hardcoded
            # "0"; the printer kept broadcasting the old gcode_start_time and
            # observers accumulated compounding durations (#1011).
            # Cap at signed int32 max: P1S firmware (01.10.00.00) clamps oversized
            # task identity fields to 2**31-1, so raw epoch-ms (13 digits, ~1.7e12)
            # overflows and every submission ends up with the same task_id from
            # the printer's perspective — the printer then treats a fresh dispatch
            # as a continuation of the last FAILED job and never leaves IDLE (#1042).
            # Modulo keeps uniqueness within a ~24-day wrap window; `or 1` guards
            # the (astronomically unlikely) zero case since task_id=0 is rejected.
            if submission_id is None:
                submission_id = str(int(time.time() * 1000) % 2_147_483_647 or 1)
            else:
                try:
                    submission_id_value = int(submission_id)
                except (TypeError, ValueError) as exc:
                    raise ValueError("submission_id must be a positive signed-int32 integer") from exc
                if not 0 < submission_id_value < 2_147_483_647:
                    raise ValueError("submission_id must be a positive signed-int32 integer")
                submission_id = str(submission_id_value)

            # Tri-state calibration (off/auto/on) → wire values. Accepts the
            # legacy bool from every existing caller (byte-identical: off/on map
            # to today's 0/1 + False/True) and the new tri-state string. `auto`
            # (2) is clamped down to `on` (1) on any model whose firmware lacks
            # the auto mode, so 2 only ever reaches a supporting machine. The
            # bool companions (`bed_leveling`/`flow_cali`) stay `mode=='on'`
            # (auto → False), matching BambuStudio. nozzle stays dual-only.
            from backend.app.schemas.calibration_mode import clamp_auto, mode_to_bool, mode_to_int
            from backend.app.utils.printer_models import (
                supports_auto_bed_leveling,
                supports_auto_flow_cali,
                supports_auto_nozzle_offset,
            )

            bed_leveling_bool = mode_to_bool(bed_levelling)
            flow_cali_bool = mode_to_bool(flow_cali)
            auto_bed_leveling_int = clamp_auto(mode_to_int(bed_levelling), supports_auto_bed_leveling(self.model))
            extrude_cali_flag_int = clamp_auto(mode_to_int(flow_cali), supports_auto_flow_cali(self.model))
            # A direct rack has a nozzle offset too (one per hotend): Studio sends the
            # option there as on dual-nozzle heads (``support_nozzle_offset_calibration``).
            nozzle_offset_cali_int = (
                clamp_auto(mode_to_int(nozzle_offset_cali), supports_auto_nozzle_offset(self.model))
                if is_dual_nozzle or layout.direct_rack
                else 0
            )

            command = {
                "print": {
                    "sequence_id": "20000",
                    "command": "project_file",
                    "param": f"Metadata/plate_{plate_id}.gcode",
                    # ⚠️ The two media use DIFFERENT URL schemes, not one scheme
                    # with the storage substituted. Internal takes the storage as
                    # the host and the bare filename with no path at all;
                    # external stays on ftp://. ``brtc://udisk/…`` does not
                    # exist — BambuStudio sends file:///media/usb0/cache/… for a
                    # removable medium, and we never print from one this way.
                    "url": (f"brtc://emmc/{filename}" if storage == "internal" else f"ftp://{filename}"),
                    # ⚠️ ``file`` stays the bare name on BOTH media. Changing it
                    # alongside the url is the natural mistake.
                    "file": filename,
                    # ⚠️ UPPERCASE here, while the tunnel's own upload frame
                    # carries the same digest in lowercase. Sent on BOTH media
                    # now: the FTP path was empty because Bambu's own capture
                    # puts a "from_sd_card" sentinel there for removable media,
                    # but Orca sends a real digest on exactly this command and
                    # this url scheme (captured off a P1S, 2026-08-16). Empty
                    # when the caller has no digest — the key is always sent,
                    # because older firmware rejects a command missing one it
                    # expects.
                    "md5": (file_md5 or "").upper(),
                    "bed_type": "auto",
                    "timelapse": timelapse,
                    "bed_leveling": bed_leveling_bool,
                    "auto_bed_leveling": auto_bed_leveling_int,
                    "flow_cali": flow_cali_bool,
                    # Hardcoded off — upstream Bambu Studio does the same for
                    # every model. Kept in the payload only because older
                    # firmware versions reject the command if the key is
                    # missing. (BamDude decision — per-print vibration cali is
                    # the standalone wizard's job; see method docstring.)
                    "vibration_cali": False,
                    "layer_inspect": layer_inspect,
                    "use_ams": use_ams,
                    # Bit 2 = "record the timelapse to internal storage".
                    # ⚠️ This key was here from the first day, pinned to "0"
                    # because it was copied out of a BambuStudio capture whose
                    # value happened to be zero — External was picked in it, and
                    # a field that reads 0 in every sample looks like padding.
                    # It is not: Studio sends "4" for Internal, and the printer
                    # obeys it over whatever the previous job did.
                    "cfg": task_cfg(timelapse=bool(timelapse), storage=timelapse_storage),
                    # extrude_cali_flag gates flow-dynamics calibration:
                    # 1 = run it, 0 = drop the stage from stg entirely.
                    # We previously sent 2 for "off" (#1478), reading 2 as "skip
                    # the explicit pass but verify stored PA via the cali stage".
                    # Live H2D 01.x testing showed 2 still queued stage 8
                    # ("Calibrating dynamic flow") — near-no-op on K, but the
                    # physical pass still runs. A BambuStudio Send-dialog capture
                    # on the same firmware sends 0 when Flow Calibration is
                    # unchecked; 0 is what actually removes stage 8 (#1721 series).
                    "extrude_cali_flag": extrude_cali_flag_int,
                    "extrude_cali_manual_mode": 0,
                    # 1 = run, 0 = drop the stage (stage 39, "Nozzle offset
                    # calibration"). Sending 2 for "off" left stage 39 queued on
                    # live H2D 01.x (same 2-vs-0 issue as extrude_cali_flag).
                    # BambuStudio exposes the toggle only for dual-nozzle
                    # machines (H2D/H2D Pro/H2C/X2D); on single-nozzle printers we
                    # always drop it so firmware never wastes cycles on a
                    # calibration their head doesn't support (#1682).
                    "nozzle_offset_cali": nozzle_offset_cali_int,
                    "subtask_name": subtask_name_from_remote_filename(filename),
                    "profile_id": "0",
                    "project_id": submission_id,
                    "subtask_id": submission_id,
                    "task_id": submission_id,
                }
            }

            # Studio's newer Auto PA is a calibration task the printer measures only when
            # the command is Studio's (X2D capture, 2026-12-03): the task name is the
            # mode's own, not the file stem; ``cfg`` "10" (the closed plugin's calibration
            # bit); ``auto_bed_leveling`` 0 (``CalibUtils::send_to_print``). With the
            # file stem and cfg "0" the print ran and ``extrusion_cali_get_result``
            # answered "Don't exist".
            from backend.app.services.auto_pa_gate import AUTO_PA_TASK_FILE, AUTO_PA_TASK_NAME

            if calibration and filename == AUTO_PA_TASK_FILE:
                command["print"]["subtask_name"] = AUTO_PA_TASK_NAME
                command["print"]["cfg"] = "10"
                command["print"]["auto_bed_leveling"] = 0

            # Add AMS mapping if provided
            if ams_mapping is not None:
                command["print"]["ams_mapping"] = flat_ams_mapping
                if not no_ams_printer:
                    command["print"]["ams_mapping2"] = ams_mapping2

            # H2C dual-nozzle-rack slicer-pick preservation (#1780).
            # ``nozzle_mapping`` carries the slicer's per-filament physical
            # nozzle position IDs (``list[int]``), JSON-string-encoded when it
            # leaves the queue item; parse here so the wire ships the array,
            # matching BambuStudio's project_file shape. Gate on
            # ``is_dual_nozzle`` — single-nozzle firmwares would ignore it and
            # we err on the side of not emitting unrecognised fields. A parse
            # failure is logged but never blocks the dispatch (fail-open — the
            # firmware falls back to its auto-pick path, i.e. pre-fix behaviour).
            # Never on a direct rack: there the tray decides the PrintTool and Studio
            # sends no nozzle_mapping (``nozzles_info`` / V0 / V1 never apply).
            if is_dual_nozzle and nozzle_mapping and not layout.direct_rack:
                try:
                    command["print"]["nozzle_mapping"] = json.loads(nozzle_mapping)
                except json.JSONDecodeError:
                    logger.warning(
                        "[%s] Invalid nozzle_mapping JSON on dispatch, omitting (firmware auto-picks): %r",
                        self.serial_number,
                        nozzle_mapping,
                    )

            # H2C nozzle rack: resolve the physical position HERE, not at
            # queueing. The file says which side a slot prints from; only the
            # printer knows which hotend is in the carriage, and it can be
            # swapped from the touchscreen between queueing a job and printing
            # it. Skipped when a VP capture already supplied nozzle_mapping —
            # BambuStudio's own pick outranks anything we derive.
            if is_nozzle_rack_model(self.model) and nozzle_slot_extruders and "nozzle_mapping" not in command["print"]:
                try:
                    slot_extruders = json.loads(nozzle_slot_extruders)
                except (json.JSONDecodeError, TypeError):
                    # TypeError covers a caller handing us the list itself
                    # rather than its JSON — the field is opaque by contract,
                    # and a print must not die over the difference.
                    slot_extruders = None
                    logger.warning(
                        "[%s] Invalid nozzle_slot_extruders JSON on dispatch, "
                        "omitting nozzle_mapping (firmware will auto-pick): %r",
                        self.serial_number,
                        nozzle_slot_extruders,
                    )

                if isinstance(slot_extruders, list):
                    rack_nozzle_id = (
                        self.state.nozzle_rack_tar_id
                        if self.state.nozzle_rack_tar_id in _RACK_NOZZLE_IDS
                        else self.state.nozzle_rack_src_id
                    )
                    resolved = resolve_rack_nozzle_mapping(slot_extruders, rack_nozzle_id)
                    if resolved is None:
                        logger.info(
                            "[%s] Nozzle rack slots %s not resolvable (tar_id=%s src_id=%s); "
                            "omitting nozzle_mapping so the firmware picks",
                            self.serial_number,
                            slot_extruders,
                            self.state.nozzle_rack_tar_id,
                            self.state.nozzle_rack_src_id,
                        )
                    else:
                        logger.info(
                            "[%s] Nozzle rack mapping: slots=%s rack_id=%s -> %s",
                            self.serial_number,
                            slot_extruders,
                            rack_nozzle_id,
                            resolved,
                        )
                        command["print"]["nozzle_mapping"] = resolved

            logger.info("[%s] Sending print command: %s", self.serial_number, json.dumps(command))
            # Remembered BEFORE the publish: the broker's echo can arrive on the
            # network thread before this line returns.
            self._remember_own_project_file(command["print"])
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
            # Record what we dispatched so /printers/{id}/camera-cover can pick
            # the right plate thumbnail even when the printer's gcode_file echo
            # is just the 3MF filename without a plate path (#1166). Match the same
            # subtask_name shape we send so the comparison in resolve_plate_id
            # works against state.subtask_name reflected back via MQTT.
            self.state.dispatched_plate_id = plate_id
            self.state.dispatched_subtask = command["print"]["subtask_name"]
            return True
        else:
            # Log why we couldn't send the command
            if not self._client:
                logger.error("[%s] Cannot start print: MQTT client not initialized", self.serial_number)
            elif not self.state.connected:
                logger.error(
                    f"[{self.serial_number}] Cannot start print: Printer not connected (client exists but disconnected). "
                    f"Connection state: {self.state.connected}, Last message: {self._last_message_time}"
                )
            self.last_start_refusal = "printer_not_connected"
            return False

    def stop_print(self) -> bool:
        """Stop the current print job."""
        if self._client and self.state.connected:
            command = {"print": {"command": "stop", "sequence_id": "0"}}
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
            logger.info("[%s] Sent stop print command", self.serial_number)
            return True
        return False

    # ---------- Printer Settings dialog publishers (Print Options tab) ----------
    # Each publisher matches BS DeviceCore/DevPrintOptions.cpp shapes. All use
    # ``print.command = "print_option"`` with one toggle field per call;
    # snapshot uses ``camera.command = "ipcam_cap_pic_set"``. Return
    # ``(success, sequence_id)``. Hold-timer is stamped on
    # ``state.printer_settings_hold`` so the push parser doesn't clobber
    # the optimistic value during the printer's confirm round-trip.

    def _publish_print_option_bool(
        self, field: str, hold_key: str, enabled: bool, legacy_option_bit: int | None = None
    ) -> tuple[bool, str | None]:
        """Publish one ``print_option`` toggle.

        ``legacy_option_bit`` adds BS's ``option`` bitmask alongside the named
        bool. Only ``auto_recovery`` gets one: BS builds it in
        ``command_set_printing_option``, which takes that single flag and nothing
        else (``option = auto_recovery << PRINT_OP_AUTO_RECOVERY``, and
        ``PRINT_OP_AUTO_RECOVERY`` is 0). The other toggles have no bit and must
        not invent one.
        """
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command: dict = {"print": {"command": "print_option", "sequence_id": seq, field: bool(enabled)}}
        if legacy_option_bit is not None:
            command["print"]["option"] = int(enabled) << legacy_option_bit
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold[hold_key] = time.time()
        return True, seq

    def _publish_print_option_int(self, field: str, hold_key: str, value: int) -> tuple[bool, str | None]:
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {"print": {"command": "print_option", "sequence_id": seq, field: int(value)}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold[hold_key] = time.time()
        return True, seq

    def print_option_auto_recovery(self, enabled: bool) -> tuple[bool, str | None]:
        # BS ships BOTH the named bool and the legacy ``option`` bitmask on this
        # one command; some firmware revisions reject it when only one is
        # present. That was known here — and written down — in a helper nothing
        # called, while the live publisher sent the bool alone.
        return self._publish_print_option_bool(
            "auto_recovery", "auto_recovery", enabled, legacy_option_bit=PRINT_OP_AUTO_RECOVERY
        )

    def print_option_sound(self, enabled: bool) -> tuple[bool, str | None]:
        return self._publish_print_option_bool("sound_enable", "sound_enable", enabled)

    def print_option_filament_tangle(self, enabled: bool) -> tuple[bool, str | None]:
        return self._publish_print_option_bool("filament_tangle_detect", "filament_tangle", enabled)

    def print_option_nozzle_blob(self, enabled: bool) -> tuple[bool, str | None]:
        return self._publish_print_option_bool("nozzle_blob_detect", "nozzle_blob", enabled)

    def print_option_nozzle_blob_v2(self, value: int) -> tuple[bool, str | None]:
        # Smart nozzle blob (BS): print_option nozzle_blob_detect_v2, 0 off / 1 on / 2 auto.
        return self._publish_print_option_int("nozzle_blob_detect_v2", "smart_nozzle_blob", value)

    def _publish_xcam_setting(self, module: str, hold_key: str, enabled: bool) -> tuple[bool, str | None]:
        """xcam_control_set for a plate/mark toggle, stamping the settings hold
        under ``hold_key`` (so the matching value-read respects it). BS routes
        these through command_xcam_control, not print_option."""
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "xcam": {
                "command": "xcam_control_set",
                "sequence_id": seq,
                "module_name": module,
                "control": bool(enabled),
                "enable": bool(enabled),
                "print_halt": True,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold[hold_key] = time.time()
        return True, seq

    def print_option_plate_type(self, enabled: bool) -> tuple[bool, str | None]:
        # BS: buildplate type toggle rides xcam_control "buildplate_marker_detector".
        return self._publish_xcam_setting("buildplate_marker_detector", "plate_type", enabled)

    def print_option_plate_align(self, enabled: bool) -> tuple[bool, str | None]:
        # BS: alignment toggle rides xcam_control "plate_offset_switch".
        return self._publish_xcam_setting("plate_offset_switch", "plate_align", enabled)

    def print_option_plate_mark(self, enabled: bool) -> tuple[bool, str | None]:
        # Legacy "detection of build plate position" — same xcam module as type.
        return self._publish_xcam_setting("buildplate_marker_detector", "plate_mark", enabled)

    def print_option_purify_air(self, value: int) -> tuple[bool, str | None]:
        return self._publish_print_option_int("air_purification", "purify_air", value)

    def set_door_open_check(self, value: int) -> tuple[bool, str | None]:
        """Set open-door detection (BS DoorOpenCheckState): 0 disable / 1 notification
        / 2 pause. Uses the ``system``/``set_door_stat`` command — NOT print_option
        (mirrors BS ``command_set_door_open_check``)."""
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {"system": {"command": "set_door_stat", "sequence_id": seq, "config": int(value)}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold["open_door"] = time.time()
        return True, seq

    def set_idle_heating(self, enabled: bool) -> tuple[bool, str | None]:
        """Toggle idle heating protection (BS ``set_against_continued_heating_mode``)."""
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "print": {"command": "set_against_continued_heating_mode", "sequence_id": seq, "enable": bool(enabled)}
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold["idle_heating"] = time.time()
        return True, seq

    def print_option_save_remote_to_storage(self, value: int) -> tuple[bool, str | None]:
        # BS: system/print_cache_set (config bool), NOT print_option.
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {"system": {"command": "print_cache_set", "sequence_id": seq, "config": bool(value)}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold["save_remote_to_storage"] = time.time()
        return True, seq

    def camera_snapshot_enable(self, enabled: bool) -> tuple[bool, str | None]:
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "camera": {
                "command": "ipcam_cap_pic_set",
                "sequence_id": seq,
                "control": "enable" if enabled else "disable",
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold["snapshot"] = time.time()
        return True, seq

    def xcam_control_for_settings(
        self,
        module: str,
        enabled: bool,
        sensitivity: str | None = None,
    ) -> tuple[bool, str | None]:
        """Publish one ``xcam_control_set`` for the Printer Settings router.

        The single writer of this command since its predecessor was deleted.
        That one always appended ``halt_print_sensitivity``, so toggling a
        detector that has no sensitivity of its own — first-layer inspection,
        the buildplate marker — still shipped a sensitivity field the printer
        then applied to whatever detector owns it. This one:
          - returns (ok, sequence_id) for audit-trail correlation,
          - omits ``halt_print_sensitivity`` when ``sensitivity is None``,
          - stamps ``printer_settings_hold[module]``.
        Wire format from BS DevPrintOptions.cpp::command_xcam_control.
        """
        if not self._client or not self.state.connected:
            return False, None
        # Our API/frontend module keys differ from the wire names BS/the printer
        # expect for several detectors — remap before publishing.
        _wire = {
            "purgechutepileup_detector": "pileup_detector",
            "nozzleclumping_detector": "clump_detector",
            "airprinting_detector": "airprint_detector",
            "displacement_detection": "model_movement_check",
            "ai_monitoring": "printing_monitor",
        }.get(module, module)
        self._sequence_id += 1
        seq = str(self._sequence_id)
        command: dict = {
            "xcam": {
                "command": "xcam_control_set",
                "sequence_id": seq,
                "module_name": _wire,
                "control": bool(enabled),
                "enable": bool(enabled),
                "print_halt": True,
            }
        }
        if sensitivity is not None:
            command["xcam"]["halt_print_sensitivity"] = sensitivity
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.printer_settings_hold[module] = time.time()
        return True, seq

    def start_calibration(
        self,
        bed_leveling: bool = False,
        vibration: bool = False,
        motor_noise: bool = False,
        nozzle_offset: bool = False,
        high_temp_heatbed: bool = False,
        lidar: bool = False,
        clump_pos: bool = False,
    ) -> bool:
        """Start printer calibration with selected options.

        Args:
            bed_leveling: Run bed leveling calibration
            vibration: Run vibration compensation calibration
            motor_noise: Run motor noise cancellation calibration
            nozzle_offset: Run nozzle offset calibration (dual nozzle printers)
            high_temp_heatbed: Run high-temperature heatbed calibration
            lidar: Run micro-lidar (xcam) calibration (X1 series)
            clump_pos: Run nozzle-clumping-detection calibration (P2S / H2S)

        Returns:
            True if command was sent, False if not connected
        """
        from backend.app.services.farm_startup_guard import farm_startup_guard

        farm_startup_guard.require()
        if not self._client or not self.state.connected:
            return False

        # Build calibration bitmask — matches BambuStudio DeviceManager.cpp
        # command_start_calibration (:1886-1892). The printer runs each selected
        # step, then returns to IDLE. Which bits are *available* is gated
        # per-model in the API (utils/printer_configs.py); the firmware ignores
        # unsupported bits.
        # Bit 0: xcam_cali (micro-lidar)
        # Bit 1: bed_leveling
        # Bit 2: vibration
        # Bit 3: motor_noise
        # Bit 4: nozzle_cali (nozzle offset)
        # Bit 5: bed_cali (high-temp heatbed)
        # Bit 6: clumppos_cali (nozzle-clumping detection)
        option = 0
        if lidar:
            option |= 1 << 0
        if bed_leveling:
            option |= 1 << 1
        if vibration:
            option |= 1 << 2
        if motor_noise:
            option |= 1 << 3
        if nozzle_offset:
            option |= 1 << 4
        if high_temp_heatbed:
            option |= 1 << 5
        if clump_pos:
            option |= 1 << 6

        if option == 0:
            logger.warning("[%s] No calibration options selected", self.serial_number)
            return False

        self._sequence_id += 1

        command = {
            "print": {
                "command": "calibration",
                "sequence_id": str(self._sequence_id),
                "option": option,
            }
        }

        command_json = json.dumps(command)
        self._client.publish(self.topic_publish, command_json, qos=1)
        logger.info(
            f"[{self.serial_number}] Starting calibration: "
            f"lidar={lidar}, bed_leveling={bed_leveling}, vibration={vibration}, "
            f"motor_noise={motor_noise}, nozzle_offset={nozzle_offset}, "
            f"high_temp_heatbed={high_temp_heatbed}, clump_pos={clump_pos} (option={option})"
        )

        return True

    def disconnect(self, timeout: float = 0):
        """Disconnect from the printer.

        Waits up to *timeout* for paho to report the disconnect, then lets the
        client go without joining its network thread — the callers are route
        handlers and the connection watchdog on the asyncio thread, and that
        join has no bound (upstream #3068).
        """
        if self._client:
            old_client = self._client
            self._disconnection_event = threading.Event()
            old_client.disconnect()
            # The callback that sets this fires on paho's thread, so it gets its
            # window before retire_paho_client detaches it.
            self._disconnection_event.wait(timeout=timeout)
            self._client = None
            retire_paho_client(old_client, self.serial_number)
            self.state.connected = False
            # ⚠️ Deliberately no on_state_change. paho's disconnect callback used
            # to land during the join, but ``_on_disconnect`` suppresses itself for
            # a clean disconnect of a printer that reported within 10 s — every
            # healthy printer — so a hand-disconnected printer never broadcast one.
            # Announcing it now would fire the connected→disconnected edge and
            # notify the user their printer went offline after they disconnected
            # it on purpose (#1752). The callers drop the client anyway.

    def send_command(self, command: dict):
        """Send a command to the printer."""
        if self._client and self.state.connected:
            # Returned so callers can pair our sequence id with paho's mid; see
            # send_gcode. Additive — every existing caller ignores it.
            return self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        return None

    def _tee_publishes(self, paho_client) -> None:
        """Fan every outgoing publish out to ``_raw_publish_handlers``.

        ⚠️ **Wrapped here, at the one place the paho client is built, and not at
        the call sites.** This class publishes from 59 of them, and the one
        method that did carry an outgoing hook — ``send_command`` — is not the
        one commands like ``ams_filament_setting`` go through, which is why the
        old in-memory debug buffer recorded a transcript missing exactly the
        messages worth reading.

        A handler must never be able to stop a command reaching the printer, so
        the fan-out is wrapped and the publish happens regardless.
        """
        original = paho_client.publish

        def _publish(topic, payload=None, qos=0, retain=False, properties=None):
            if self._raw_publish_handlers and payload is not None:
                raw = payload.encode("utf-8") if isinstance(payload, str) else payload
                for handler in list(self._raw_publish_handlers):
                    try:
                        handler(topic, raw)
                    except Exception:
                        logger.debug("[%s] raw-publish handler crashed", self.serial_number, exc_info=True)
            return original(topic, payload, qos, retain, properties)

        paho_client.publish = _publish

    def register_raw_publish_handler(self, handler: Callable[[str, bytes], None]) -> None:
        """Register a handler invoked for every outgoing MQTT publish.

        Mirrors :meth:`register_raw_message_handler` for the other direction, so
        a recording holds both halves of the conversation. Handlers run on the
        caller's thread and must not block; exceptions are caught.
        """
        if handler not in self._raw_publish_handlers:
            self._raw_publish_handlers.append(handler)

    def unregister_raw_publish_handler(self, handler: Callable[[str, bytes], None]) -> None:
        """Unregister a previously-registered raw-publish handler."""
        try:
            self._raw_publish_handlers.remove(handler)
        except ValueError:
            pass

    def register_raw_message_handler(self, handler: Callable[[str, bytes], None]) -> None:
        """Register a handler invoked for every incoming MQTT message.

        Used by the VP MQTT bridge to republish the printer's report pushes to
        slicers connected to a virtual printer in non-proxy mode. Handlers run
        on paho's network thread and must not block; exceptions are caught.
        """
        if handler not in self._raw_message_handlers:
            self._raw_message_handlers.append(handler)

    def unregister_raw_message_handler(self, handler: Callable[[str, bytes], None]) -> None:
        """Unregister a previously-registered raw-message handler."""
        try:
            self._raw_message_handlers.remove(handler)
        except ValueError:
            pass

    def publish_raw(self, topic: str, payload: bytes | str, qos: int = 1) -> bool:
        """Publish a pre-formed payload directly to the printer's MQTT broker.

        Used by the VP MQTT bridge to forward slicer-originated commands
        without going through ``send_command``'s sequence-id mangling. Returns
        False if the underlying paho client isn't ready.
        """
        if self._client is None:
            return False
        try:
            info = self._client.publish(topic, payload, qos=qos)
            return info.rc == mqtt.MQTT_ERR_SUCCESS
        except Exception:
            logger.exception("[%s] publish_raw failed for topic=%s", self.serial_number, topic)
            return False

    def _observe_dry_cycles(
        self, ams_units: list, carried: set[int] | frozenset[int] = frozenset(), ams_exist_bits: object = None
    ) -> None:
        """Keep the per-unit drying-cycle record and report a cycle that ended.

        Called for status frames only, with the units whose countdown the
        printer just reported (``carried``). A frame without ``dry_time`` says
        nothing, and a 0 inside a live phase is the firmware's transient zero —
        the same two readings the drying-complete edge refuses. The report is
        what the printer showed of the cycle, whoever started it: BamDude, the
        printer's screen or the slicer.

        A unit that left the printer while counting loses its record with no
        report: whatever is seen under that id later is another cycle, and may
        be another unit over other spools. "Left" is the frame's own unit mask
        (``ams_exist_bits``) with the unit's bit clear - never a list that
        merely does not name it, which is how the printer reports the active
        unit during a print. Only a regular AMS (id 0-3, its own bit) is read,
        or a mask naming no unit at all: the AMS-HT bits are not inferred, as
        ``printer_feed_snapshot`` does not infer them.
        """
        mask: int | None = None
        if ams_exist_bits is not None and not isinstance(ams_exist_bits, bool):
            try:
                mask = ams_exist_bits if isinstance(ams_exist_bits, int) else int(str(ams_exist_bits), 16)
            except (TypeError, ValueError):
                mask = None
        if mask is not None and mask < 0:
            mask = None

        def gone(ams_id: int) -> bool:
            return mask is not None and (mask == 0 or (0 <= ams_id < 4 and not mask & (1 << ams_id)))

        for ams_id in [known for known in self._dry_cycles if gone(known)]:
            del self._dry_cycles[ams_id]
            self._drying_targets.pop(ams_id, None)
            self._dry_cut_off.discard(ams_id)
            self._drying_stops_sent.discard(ams_id)
            self._dry_cycle_gone.add(ams_id)
        for ams_unit in ams_units:
            try:
                ams_id = int(ams_unit.get("id", -1))
                raw_dry_time = ams_unit.get("dry_time")
                current = int(raw_dry_time) if raw_dry_time is not None else None
            except (TypeError, ValueError, AttributeError):
                continue
            if ams_id < 0 or current is None:
                continue
            if gone(ams_id):
                self._dry_cycle_gone.add(ams_id)
                continue
            if ams_id in self._dry_cycle_gone:
                # Back only when a frame names its countdown itself; until then
                # the merged value is the old unit's.
                if ams_id not in carried:
                    continue
                self._dry_cycle_gone.discard(ams_id)
            if current <= 0 and ams_unit.get("dry_status") in _ACTIVE_DRY_STATUSES:
                continue
            seen_before = ams_id in self._dry_cycles
            cycle = self._dry_cycles.get(ams_id)
            if current > 0:
                if cycle is None:
                    if seen_before:
                        # Rising from an observed 0: whatever stop was sent
                        # belonged to a cycle that is over (upstream #3714).
                        self._drying_stops_sent.discard(ams_id)
                        self._dry_cut_off.discard(ams_id)
                    self._dry_cycles[ams_id] = {
                        "peak": current,
                        "last": current,
                        # A rise from an observed 0 is the cycle's first minute;
                        # a first sighting already counting down is not.
                        "start_seen": seen_before,
                        "target": self._drying_targets.get(ams_id),
                        # On a rack AMS, the slots its dryer holds while the
                        # cycle runs (upstream #3891).
                        "slots": dry_zone_slots(ams_unit),
                    }
                else:
                    cycle["last"] = current
                    if current > int(cycle["peak"]):
                        cycle["peak"] = current
                    if not cycle.get("slots"):
                        cycle["slots"] = dry_zone_slots(ams_unit)
                continue
            self._dry_cycles[ams_id] = None
            interrupted = ams_id in self._dry_cut_off or ams_id in self._drying_stops_sent
            self._dry_cut_off.discard(ams_id)
            self._drying_stops_sent.discard(ams_id)
            if cycle is None or not self.on_drying_cycle_end:
                continue
            target = cycle.get("target")
            target_temp = target_hours = None
            if isinstance(target, dict):
                try:
                    target_temp = int(target.get("temp") or 0) or None
                    target_hours = int(target.get("duration_hours") or 0) or None
                except (TypeError, ValueError):
                    target_temp = target_hours = None
            self.on_drying_cycle_end(
                DryingCycleEnd(
                    ams_id=ams_id,
                    remaining_minutes=int(cycle["last"]),
                    peak_minutes=int(cycle["peak"]),
                    start_seen=bool(cycle["start_seen"]),
                    target_temp=target_temp,
                    target_hours=target_hours,
                    interrupted=interrupted,
                    slots=self._drying_cycle_slots(ams_id, ams_unit, cycle),
                )
            )

    def _drying_cycle_slots(self, ams_id: int, ams_unit: dict, cycle: dict) -> tuple[int, ...] | None:
        """The slots an ended cycle dried: None for a unit that dries whole (upstream #3891).

        A rack AMS dries only its dryer's slots: the ones seen while the cycle
        ran, else the ones reported at its end; with neither, the empty tuple
        says no slot is known to have been dried.
        """
        if not is_zmulti(self.tray_layout().ams_type(ams_id)):
            return None
        seen = cycle.get("slots")
        if isinstance(seen, tuple) and seen:
            return seen
        return dry_zone_slots(ams_unit)

    @staticmethod
    def _drying_cooling_temp(unit: dict | None, ams_type: AmsType, filament: str) -> int:
        """BS's ``cooling_temp``: the softening temperature of the drying filament's preset for this AMS type.

        Studio takes the preset of the tray the operator picked; here the tray of
        the unit's dryer (its zone on a rack AMS) whose type is the one being
        dried, else any of its trays; without a preset, Bambu PLA Basic's
        (``filament_dev_params``).
        """
        from backend.app.services import filament_dev_params

        filament_id = None
        slots = (unit or {}).get("dry_zone_slots")
        wanted = (filament or "").strip().upper()
        candidates = [
            t
            for t in (unit or {}).get("tray") or []
            if isinstance(t, dict) and (not slots or as_int(t.get("id")) in slots) and t.get("tray_info_idx")
        ]
        for tray in candidates:
            if wanted and str(tray.get("tray_type") or "").strip().upper() == wanted:
                filament_id = str(tray["tray_info_idx"])
                break
        if filament_id is None and candidates:
            filament_id = str(candidates[0]["tray_info_idx"])
        return filament_dev_params.softening(filament_id, ams_type)

    def send_drying_command(
        self, ams_id: int, temp: int, duration: int, mode: int = 1, filament: str = "", rotate_tray: bool = False
    ):
        """Send AMS drying start/stop command.

        Args:
            ams_id: AMS unit ID (0-3 for AMS 2 Pro, 128-135 for AMS-HT)
            temp: Target drying temperature (45-65 for AMS 2 Pro, 45-85 for AMS-HT)
            duration: Drying duration in hours
            mode: 1=start, 0=stop
            filament: Filament type string (e.g. "PLA", "PETG")
            rotate_tray: Whether to rotate the spool during drying for even heat

        ``cooling_temp`` is Bambu Studio's (``AMSDryControl::start_sending_drying_command``):
        the softening temperature of the chosen filament's preset for this AMS type
        (``services/filament_dev_params``; without a preset Bambu PLA Basic's). A
        rack AMS's dryer adds its own fields (``direct_rack.drying_fields``): an
        AMS 3H's zone on start, the P3C module's ``is_ht``; neither rotates a spool.
        """
        from backend.app.utils.direct_rack import drying_fields

        layout = self.tray_layout()
        if layout.direct_rack and not layout.accepts_slot(ams_id, 0):
            logger.info("[%s] drying for AMS %s not sent: no such unit", self.serial_number, ams_id)
            return False
        if not self._client:
            return False
        ams_type = layout.ams_type(ams_id)
        unit = find_raw_ams_unit(self.state.raw_data, ams_id)
        rack_fields = drying_fields(ams_type, unit, start=mode == 1)
        if is_zmulti(ams_type):
            # Neither rack AMS retracts by itself, so neither rotates a spool (``AMSDryControl.cpp:1242-1245``).
            rotate_tray = False
        self._sequence_id += 1
        # A2L AMS-Lite: normalised id 6 → physical 16 on the wire (the Lite does
        # not actually support drying, but keep the translation consistent). The
        # _drying_targets dict stays keyed by the normalised id so the
        # on_drying_complete callback matches the telemetry.
        wire_ams_id = A2L_LITE_PHYSICAL_AMS_ID if ams_id == A2L_LITE_NORMALIZED_AMS_ID else ams_id
        command = {
            "print": {
                "sequence_id": str(self._sequence_id),
                "command": "ams_filament_drying",
                "ams_id": wire_ams_id,
                **({"zone_id": rack_fields["zone_id"]} if "zone_id" in rack_fields else {}),
                "temp": temp,
                "cooling_temp": self._drying_cooling_temp(unit, ams_type, filament) if mode == 1 else 0,
                "duration": duration,
                "humidity": 0,
                "mode": mode,
                "rotate_tray": rotate_tray,
                "filament": filament,
                "close_power_conflict": False,
                **({"is_ht": rack_fields["is_ht"]} if "is_ht" in rack_fields else {}),
            }
        }
        # Log the full wire JSON at INFO so support bundles capture exactly
        # what we sent — needed to diagnose silent rejections (#1447) where
        # the printer ACKs the command but never starts/stops drying.
        # Paired with the ams_filament_drying verdict INFO log so
        # both halves of the conversation land in the bundle by default.
        wire_json = json.dumps(command)
        self._client.publish(self.topic_publish, wire_json, qos=1)
        logger.info(
            "[%s] Sent ams_filament_drying: %s",
            self.serial_number,
            wire_json,
        )
        # Cache the active-cycle target so the badge can show "PETG @ 65°C"
        # while drying — Bambu only echoes dry_time on subsequent pushes.
        if mode == 1:
            self._drying_targets[ams_id] = {
                "filament": filament or "",
                "temp": int(temp),
                "duration_hours": int(duration),
            }
            # A start sent over a cycle still counting replaces it without the
            # countdown passing through 0: the next status frame begins a fresh
            # record, so the new target and length are the ones reported.
            if self._dry_cycles.get(ams_id) is not None:
                self._dry_cycles[ams_id] = None
            self._drying_stops_sent.discard(ams_id)
        else:
            self._drying_targets.pop(ams_id, None)
            # The cycle's end is ours: its record says interrupted, so a stop
            # near the end is never announced as a finished drying (upstream #3714).
            self._drying_stops_sent.add(ams_id)
        self._restart_dry_countdown_watch(ams_id)
        return True

    @staticmethod
    def _entry_nozzle_diameter(entry: dict, envelope: dict) -> str:
        """Which nozzle a calibration entry belongs to (#1748).

        The printer puts ``nozzle_diameter`` on the ``extrusion_cali_get``
        **envelope**. A per-filament entry carries ``setting_id``,
        ``filament_id``, ``name``, ``k_value``, ``n_coef`` and ``cali_idx`` —
        and, on every single-nozzle model, nothing else. Reading it off the
        entry and defaulting to ``"0.4"`` therefore reported *every* profile on
        a 0.6 or 0.8 mm machine as 0.4 mm, while the correct value sat unread on
        the envelope two lines away.

        That was never cosmetic. Editing a profile is delete-and-re-add on
        single-nozzle printers and the dialog rebuilds the diameter from what it
        was shown, so saving an untouched 0.6 mm profile stored it back as 0.4.
        Deletes aimed ``extrusion_cali_del`` at the wrong nozzle the same way.
        And the ``cali_idx`` cascade keys off ``KProfile.nozzle_diameter``
        (``calibration_service.py`` sync path), so on 0.6/0.8 it wrote DB rows
        under the wrong diameter and a spool's profile assignment silently
        failed to stick — the "cannot auto-map a K-profile" half of the report,
        fixed here at the source rather than at each consumer.

        It never reproduced on H2D because that firmware *does* repeat the field
        per entry; the entry is preferred for exactly that reason, and resolved
        per row — a dual-nozzle payload can carry one of each.

        ``"0.4"`` survives only as the floor for a payload that names no
        diameter anywhere: the field is not optional downstream. It is now
        reached when the printer told us nothing, instead of on every entry from
        every single-nozzle machine.
        """
        for value in (entry.get("nozzle_diameter"), envelope.get("nozzle_diameter")):
            if value not in (None, ""):
                return str(value)
        return "0.4"

    def _handle_extrusion_cali_history(self, data: dict) -> None:
        """Mirror ``extrusion_cali_get`` push into ``state.extrusion_cali_history``.

        Same payload that ``_handle_kprofile_response`` reads into the
        legacy KProfile list; this one parses into typed ``PACalibHistoryEntry``
        with float k_value / n_coef and float nozzle_diameter for the new
        Filament Calibration History modal.
        """
        filaments = data.get("filaments", [])
        if not isinstance(filaments, list):
            return
        history: list = []
        for f in filaments:
            if not isinstance(f, dict):
                continue
            try:
                history.append(
                    PACalibHistoryEntry(
                        cali_idx=int(f.get("cali_idx", -1)),
                        name=str(f.get("name", "")),
                        filament_id=str(f.get("filament_id", "")),
                        setting_id=str(f.get("setting_id", "") or ""),
                        nozzle_diameter=float(self._entry_nozzle_diameter(f, data)),
                        nozzle_volume_type=str(f.get("nozzle_volume_type", "standard") or "standard"),
                        extruder_id=int(f.get("extruder_id", 0)),
                        k_value=float(f.get("k_value", 0.0) or 0.0),
                        n_coef=float(f.get("n_coef", 0.0) or 0.0),
                        nozzle_pos=self._entry_nozzle_pos(f),
                        nozzle_sn=str(f.get("nozzle_sn", "") or ""),
                    )
                )
            except (ValueError, TypeError):
                # Tolerate malformed rows; keep the rest of the history.
                pass
        # Filed per nozzle like the K-profile list of the same payload — the
        # modal used to show whichever diameter was answered last.
        if self._file_by_nozzle(
            self._cali_history_by_nozzle, history, data.get("nozzle_diameter"), lambda h: h.nozzle_diameter
        ):
            self.state.extrusion_cali_history = [
                h for nozzle in sorted(self._cali_history_by_nozzle) for h in self._cali_history_by_nozzle[nozzle]
            ]

    def _handle_extrusion_cali_get_result(self, data: dict) -> None:
        """Parse the X1 auto-cali result batch into ``state.extrusion_cali_results``.

        Marks ``extrusion_cali_status='completed'`` so the wizard hook can
        advance from the Running step to the Save step.
        """
        filaments = data.get("filaments", [])
        if not isinstance(filaments, list):
            return
        results: list = []
        # Studio's newer automatic method answers ``tray_id: -1`` (seen on an X2D,
        # 2026-12-03); ``DevCalib::ParsePAResult`` re-derives it from ams/slot then.
        new_auto = getattr(self.state, "is_support_new_auto_cali", False) is True
        for f in filaments:
            if not isinstance(f, dict):
                continue
            try:
                tray_id = int(f.get("tray_id", 0))
                if new_auto and "tray_id" in f:
                    tray_id = self.tray_layout().global_tray_id(int(f.get("ams_id", 0)), int(f.get("slot_id", 0)))
                results.append(
                    ExtrusionCaliResult(
                        tray_id=tray_id,
                        ams_id=int(f.get("ams_id", 0)),
                        slot_id=int(f.get("slot_id", 0)),
                        extruder_id=int(f.get("extruder_id", 0)),
                        nozzle_diameter=float(self._entry_nozzle_diameter(f, data)),
                        nozzle_volume_type=str(f.get("nozzle_volume_type", "standard") or "standard"),
                        filament_id=str(f.get("filament_id", "")),
                        setting_id=str(f.get("setting_id", "") or ""),
                        k_value=float(f.get("k_value", 0.0) or 0.0),
                        n_coef=float(f.get("n_coef", 0.0) or 0.0),
                        confidence=int(f.get("confidence", -1)),
                        nozzle_pos_id=self._entry_nozzle_pos(f),
                        nozzle_sn=str(f.get("nozzle_sn", "") or ""),
                    )
                )
            except (ValueError, TypeError):
                pass
        self.state.extrusion_cali_results = results
        self.state.extrusion_cali_status = "completed"

    def _mounted_hotend_addr(self) -> int | None:
        """A direct rack: the dock of the hotend on the toolhead (its nozzle entry ``id 0`` names its ``addr_id``)."""
        for entry in self.state.nozzle_rack or []:
            if isinstance(entry, dict) and as_int(entry.get("id")) == 0:
                return as_int(entry.get("addr_id"))
        return None

    def _entry_nozzle_pos(self, entry: dict) -> int:
        """A calibration row's ``nozzle_pos`` (BS's key; ``nozzle_pos_id`` read as a fallback), -1 when absent.

        On a direct rack (``support_nozzle_pos_to_nozzle_addr``, N10 / N11) a row
        of position 0 / 1 — the extruder — is the hotend mounted there and is
        rewritten to ``0x10 | addr`` (BS ``normalize_nozzle_pos_to_addr``,
        ``DevCalib.cpp:233-243``).
        """
        raw = as_int(entry.get("nozzle_pos", entry.get("nozzle_pos_id")))
        if raw is None:
            return -1
        if raw in (0, 1) and self.direct_rack:
            addr = self._mounted_hotend_addr()
            if addr is not None:
                return 0x10 | addr
        return raw

    def _parse_kprofile_entry(self, entry: dict, envelope: dict, default_idx: int) -> KProfile:
        """One row of an ``extrusion_cali_get`` answer."""
        return KProfile(
            slot_id=entry.get("cali_idx", default_idx),
            extruder_id=int(entry.get("extruder_id", 0)),
            nozzle_id=str(entry.get("nozzle_id", "")),
            nozzle_diameter=self._entry_nozzle_diameter(entry, envelope),
            filament_id=str(entry.get("filament_id", "")),
            name=str(entry.get("name", "")),
            k_value=str(entry.get("k_value", "0.000000")),
            n_coef=str(entry.get("n_coef", "0.000000")),
            ams_id=int(entry.get("ams_id", 0)),
            tray_id=int(entry.get("tray_id", -1)),
            setting_id=entry.get("setting_id"),
            nozzle_pos=self._entry_nozzle_pos(entry),
            nozzle_sn=str(entry.get("nozzle_sn", "") or ""),
        )

    @staticmethod
    def _kprofiles_digest(profiles: list[KProfile]) -> str:
        """Stable hash of the printer's K-profile list. Same set ↔ same hash,
        regardless of MQTT push duplication. Includes ``slot_id`` so the
        printer's own reorders also count as a change worth syncing to DB."""
        import hashlib

        payload = sorted(
            (
                p.slot_id,
                p.extruder_id,
                p.nozzle_id,
                p.nozzle_diameter,
                p.filament_id,
                p.name,
                p.k_value,
                p.n_coef,
                p.setting_id or "",
                p.nozzle_pos,
                p.nozzle_sn,
            )
            for p in profiles
        )
        return hashlib.md5(repr(payload).encode("utf-8")).hexdigest()

    def _maybe_notify_kprofiles_changed(self, profiles: list[KProfile]) -> None:
        """Fire ``on_kprofiles_changed`` only when the list actually differs
        from the previous push. Saves the DB-sync round-trip on the periodic
        broadcast Bambu firmware emits even when nothing changed."""
        if not self.on_kprofiles_changed:
            return
        digest = self._kprofiles_digest(profiles)
        if digest == self._last_kprofiles_hash:
            return
        self._last_kprofiles_hash = digest
        try:
            self.on_kprofiles_changed()
        except Exception as e:  # noqa: BLE001
            logger.warning("[%s] on_kprofiles_changed callback failed: %s", self.serial_number, e)

    @staticmethod
    def _nozzle_key(value) -> str | None:
        """One spelling per diameter: ``"0.4"``, ``"0.40"`` and ``0.4`` are one
        bucket, or the same table would be filed twice and every entry doubled."""
        if value in (None, ""):
            return None
        try:
            return f"{float(value):g}"
        except (TypeError, ValueError):
            return str(value)

    def _file_by_nozzle(
        self, buckets: dict[str, list], items: list, response_nozzle, diameter_of, *, full: bool = False
    ) -> bool:
        """File one response's items under the diameter it describes.

        The envelope's diameter names the table, so that bucket is replaced
        wholesale — an empty answer empties it — and every other bucket is left
        alone. Without an envelope diameter the items name their own buckets; an
        answer that names neither is not attributable and changes nothing.
        ``full`` — the answer to a direct rack's whole-table read (Studio's
        ``supports_full_pa_calib_table``) — replaces every bucket: a diameter
        it does not name holds nothing any more. Returns whether anything was filed.
        """
        fresh: dict[str, list] = {}
        key = self._nozzle_key(response_nozzle)
        if key is not None and not full:
            fresh[key] = list(items)
        else:
            for item in items:
                fresh.setdefault(self._nozzle_key(diameter_of(item)) or "", []).append(item)
        if full:
            buckets.clear()
            buckets.update(fresh)
            return True
        if not fresh:
            return False
        buckets.update(fresh)
        return True

    def _store_kprofiles(self, profiles: list[KProfile], response_nozzle, *, full: bool = False) -> None:
        """File a calibration table under its nozzle and publish the union.

        ``state.kprofiles`` stays a flat list because that is what its readers
        take; the ones that need a single profile filter it by
        ``nozzle_diameter`` / ``extruder_id`` (``kprofile_lookup`` for the card,
        ``apply_active_calibration_to_slot`` for a bind). The change signal is
        computed over the union, so an empty answer for a nozzle that holds
        nothing — the backup's 0.8 probe — is not a change.
        """
        if not self._file_by_nozzle(
            self._kprofiles_by_nozzle, profiles, response_nozzle, lambda p: p.nozzle_diameter, full=full
        ):
            return
        if full:
            self.state.kprofiles_complete = True
        self.state.kprofiles = [
            kp for nozzle in sorted(self._kprofiles_by_nozzle) for kp in self._kprofiles_by_nozzle[nozzle]
        ]
        self._maybe_notify_kprofiles_changed(self.state.kprofiles)

    def _handle_kprofile_response(self, data: dict):
        """Handle K-profile response from printer."""
        response_nozzle = data.get("nozzle_diameter")
        response_seq_id = str(data.get("sequence_id", "")) or None
        filaments = data.get("filaments", [])

        # Correlate by the sequence_id we sent; otherwise by the nozzle diameter —
        # whatever id the frame carries, an absent one (older firmware) or
        # somebody else's (another request, the slicer's, the printer's own
        # broadcast). ⚠️ That is deliberate, not a loose match: a table for a
        # diameter is the printer's one table for it, whoever asked, and
        # BambuStudio does not compare the id at all — it takes the next
        # ``extrusion_cali_get`` answer for the request at the head of its queue
        # (``DevCalib::ExtrusionCalibGetTableParse``). The nozzle fallback cannot
        # tell two concurrent requests apart, so it stays the *fallback*, never
        # the primary.
        waiter_key: str | None = None
        if response_seq_id and response_seq_id in self._kprofile_waiters:
            waiter_key = response_seq_id
        elif response_nozzle is not None:
            for key, (_event, expected_nozzle, _data) in self._kprofile_waiters.items():
                if expected_nozzle == response_nozzle:
                    waiter_key = key
                    break

        has_pending_request = waiter_key is not None

        # Log all incoming responses when we have a pending request (for debugging)
        if has_pending_request:
            logger.info(
                f"[{self.serial_number}] K-profile response: nozzle={response_nozzle}, "
                f"seq_id={response_seq_id}, {len(filaments)} profiles, matched waiter={waiter_key}"
            )
        elif self._kprofile_waiters:
            # Unsolicited: the printer broadcasts 0.4mm profiles constantly, so a
            # frame that matches no waiter is not an error — just not ours.
            logger.debug(
                f"[{self.serial_number}] Ignoring unmatched K-profile frame: "
                f"nozzle={response_nozzle}, seq_id={response_seq_id}"
            )

        # If no pending request, this is just a broadcast - update state silently and return early
        if not has_pending_request:
            # Still parse profiles to keep state updated, but don't log
            profiles = []
            for f in filaments:
                if isinstance(f, dict):
                    try:
                        profiles.append(self._parse_kprofile_entry(f, data, 0))
                    except (ValueError, TypeError):
                        pass  # Skip malformed K-profile entries; remaining profiles still usable
            self._store_kprofiles(profiles, response_nozzle)
            # Worth a line: this is the printer answering somebody else, and it
            # was the quietest way for the card's K values to change under us.
            logger.debug(
                "[%s] Adopted unsolicited K-profile table: nozzle=%s, %d profiles",
                self.serial_number,
                response_nozzle or "?",
                len(profiles),
            )
            return

        profiles = []

        for i, f in enumerate(filaments):
            if isinstance(f, dict):
                try:
                    # cali_idx is the actual slot/calibration index from the printer
                    profiles.append(self._parse_kprofile_entry(f, data, i))
                except (ValueError, TypeError) as e:
                    logger.warning("Failed to parse K-profile: %s", e)

        # The answer to a direct rack's whole-table read replaces every diameter's table.
        full = self._kprofile_waiters.get(waiter_key, (None, None, None))[1] == FULL_KPROFILE_TABLE
        self._store_kprofiles(profiles, response_nozzle, full=full)

        # Deliver to the waiter this frame was correlated to, and only that one.
        # It gets THIS response's table, not the union: the caller asked about
        # one diameter and renders exactly that.
        # Captured in a local first to avoid a TOCTOU race: the asyncio thread can
        # drop the entry between the lookup and the .set() call, and MQTT
        # callbacks run on a different thread.
        entry = self._kprofile_waiters.get(waiter_key) if waiter_key else None
        if entry:
            event, expected_nozzle, _ = entry
            self._kprofile_waiters[waiter_key] = (event, expected_nozzle, profiles)
            logger.info("[%s] Got %s K-profiles for nozzle=%s", self.serial_number, len(profiles), response_nozzle)
            if self._loop and self._loop.is_running():
                self._loop.call_soon_threadsafe(event.set)
            else:
                # Fallback for when loop is not available
                event.set()

    async def get_kprofiles(
        self, nozzle_diameter: str = "0.4", timeout: float = 5.0, max_retries: int = 3
    ) -> list[KProfile]:
        """Request K-profiles from the printer with retry logic.

        Bambu printers sometimes ignore the first K-profile request, so we
        implement retry logic to ensure reliable retrieval.

        Args:
            nozzle_diameter: Filter by nozzle diameter (e.g., "0.4")
            timeout: Timeout in seconds to wait for each response attempt
            max_retries: Maximum number of retry attempts

        Returns:
            List of KProfile objects — empty when the printer ANSWERED with an
            empty table for that nozzle.

        Raises:
            KProfileReadError: the table was not read (not connected, or no
            attempt was answered). Never an empty list for that: "not read"
            and "holds nothing" lead every caller to different actions.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot get K-profiles: not connected", self.serial_number)
            raise KProfileReadError("printer not connected")

        # Capture current event loop for thread-safe callback
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("[%s] No running event loop", self.serial_number)
            raise KProfileReadError("no running event loop") from None

        # A direct rack (H3C, P3C) reads its table whole, as Studio does
        # (``supports_full_pa_calib_table``: ``{filament_id: ""}``, no diameter); the
        # answer replaces every diameter's table and the caller gets its own diameter's rows.
        full_table = self.direct_rack
        for attempt in range(max_retries):
            # One waiter per request, keyed by the sequence_id we are about to
            # send. Registered BEFORE publishing so a fast reply cannot arrive
            # before there is anything to deliver it to.
            self._sequence_id += 1
            seq_id = str(self._sequence_id)
            self._kprofile_waiters[seq_id] = (
                asyncio.Event(),
                FULL_KPROFILE_TABLE if full_table else nozzle_diameter,
                None,
            )

            # Send the command with nozzle_diameter filter
            command = {
                "print": {
                    "command": "extrusion_cali_get",
                    "filament_id": "",
                    **({} if full_table else {"nozzle_diameter": nozzle_diameter}),
                    "sequence_id": seq_id,
                }
            }

            logger.info(
                f"[{self.serial_number}] Requesting K-profiles for nozzle_diameter={nozzle_diameter} (attempt {attempt + 1}/{max_retries})"
            )
            logger.debug("[%s] K-profile request JSON: %s", self.serial_number, json.dumps(command))
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)

            # Wait for the reply correlated to THIS request's sequence_id.
            try:
                event = self._kprofile_waiters[seq_id][0]
                await asyncio.wait_for(event.wait(), timeout=timeout)
                profiles = self._kprofile_waiters[seq_id][2] or []
                if full_table:
                    wanted = self._nozzle_key(nozzle_diameter)
                    profiles = [p for p in profiles if self._nozzle_key(p.nozzle_diameter) == wanted]
                logger.info(
                    f"[{self.serial_number}] Got {len(profiles)} K-profiles for nozzle={nozzle_diameter} on attempt {attempt + 1}"
                )
                return profiles
            except TimeoutError:
                logger.warning(
                    f"[{self.serial_number}] Timeout on K-profiles request attempt {attempt + 1}/{max_retries}"
                )
                if attempt < max_retries - 1:
                    # Brief delay before retry
                    await asyncio.sleep(0.5)
            finally:
                # Only this request's entry — a concurrent caller's waiter must
                # survive, which is the entire point of the registry.
                self._kprofile_waiters.pop(seq_id, None)

        logger.error("[%s] Failed to get K-profiles after %s attempts", self.serial_number, max_retries)
        raise KProfileReadError(f"no answer for nozzle {nozzle_diameter} after {max_retries} attempts")

    def set_kprofile(
        self,
        filament_id: str,
        name: str,
        k_value: str,
        nozzle_diameter: str = "0.4",
        nozzle_id: str = "HS00-0.4",
        extruder_id: int = 0,
        setting_id: str | None = None,
        slot_id: int = 0,
        cali_idx: int | None = None,
        nozzle_pos: int | None = None,
        nozzle_sn: str | None = None,
        n_coef: str | None = None,
    ) -> str | None:
        """Set/update a K-profile on the printer.

        ``nozzle_pos`` / ``nozzle_sn`` — the hotend of a direct rack the row is for
        (``0x10 + addr``) — ride along when given, as Studio's
        ``command_set_pa_calibration`` sends them (``nozzle_pos_id >= 0``).

        The entry is :func:`_kprofile_entry`, Studio's shape: an edit keeps the row's
        own ``n_coef`` (an automatic result's 0.75 was zeroed by every K edit).

        Args:
            filament_id: Bambu filament identifier
            name: Profile name
            k_value: Pressure advance value (e.g., "0.020000")
            nozzle_diameter: Nozzle diameter (e.g., "0.4")
            nozzle_id: Nozzle identifier (e.g., "HS00-0.4")
            extruder_id: Extruder ID (0 or 1 for dual nozzle)
            setting_id: Existing setting ID for updates, None for new
            slot_id: Calibration index (cali_idx) for the profile
            cali_idx: For edits, the existing slot being edited (enables in-place edit)

        Returns:
            The ``sequence_id`` the command was published under — pass it to
            :meth:`await_cali_ack` to learn the printer's verdict — or ``None``
            when nothing was sent. Never the empty string: ``_sequence_id`` is
            incremented before use, so the value is always ≥ 1 and a caller can
            test it for truth.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set K-profile: not connected", self.serial_number)
            return None

        self._sequence_id += 1

        # The printer identifies a row by cali_idx: a new profile (slot_id=0) names
        # none, an edit the row it changes.
        effective_cali_idx = cali_idx if cali_idx is not None else (-1 if slot_id == 0 else slot_id)
        filament_entry = _kprofile_entry(
            filament_id=filament_id,
            name=name,
            k_value=k_value,
            n_coef=n_coef,
            nozzle_diameter=nozzle_diameter,
            nozzle_id=nozzle_id,
            extruder_id=extruder_id,
            setting_id=setting_id,
            new=slot_id == 0,
            cali_idx=effective_cali_idx,
            nozzle_pos=nozzle_pos,
            nozzle_sn=nozzle_sn,
        )

        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "extrusion_cali_set",
                "filaments": [filament_entry],
                "nozzle_diameter": nozzle_diameter,
                "sequence_id": seq,
            }
        }

        command_json = json.dumps(command)
        logger.info(
            f"[{self.serial_number}] Setting K-profile: {name} = {k_value} (cali_idx={effective_cali_idx}, new={slot_id == 0})"
        )
        logger.debug("[%s] K-profile SET command: %s", self.serial_number, command_json)
        # Registered before publishing: the reply can land on the MQTT thread
        # before this call returns, and a verdict with nowhere to go is dropped.
        self._pending_cali_acks[seq] = None
        self._client.publish(self.topic_publish, command_json, qos=1)
        return seq

    def set_kprofiles_batch(
        self,
        profiles: list[dict],
        nozzle_diameter: str = "0.4",
    ) -> str | None:
        """Set multiple K-profiles in a single command (for dual-nozzle).

        Args:
            profiles: List of profile dicts, each with:
                - filament_id, name, k_value, nozzle_id, extruder_id, setting_id (optional), slot_id
            nozzle_diameter: Common nozzle diameter for all profiles

        Returns:
            The published ``sequence_id``, or ``None`` when nothing was sent.
            See :meth:`set_kprofile`.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set K-profiles batch: not connected", self.serial_number)
            return None

        self._sequence_id += 1

        filament_entries = []
        for p in profiles:
            slot_id = p.get("slot_id", 0)
            cali_idx = p.get("cali_idx")
            filament_entries.append(
                _kprofile_entry(
                    filament_id=p.get("filament_id", ""),
                    name=p.get("name", ""),
                    k_value=p.get("k_value", "0.020000"),
                    n_coef=p.get("n_coef"),
                    nozzle_diameter=nozzle_diameter,
                    nozzle_id=p.get("nozzle_id", f"HS00-{nozzle_diameter}"),
                    extruder_id=p.get("extruder_id", 0),
                    setting_id=p.get("setting_id"),
                    new=slot_id == 0,
                    cali_idx=cali_idx if cali_idx is not None else (-1 if slot_id == 0 else slot_id),
                    # A direct rack's hotend, when the row names one (git restore, Settings).
                    nozzle_pos=p.get("nozzle_pos"),
                    nozzle_sn=p.get("nozzle_sn"),
                )
            )

        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "extrusion_cali_set",
                "filaments": filament_entries,
                "nozzle_diameter": nozzle_diameter,
                "sequence_id": seq,
            }
        }

        command_json = json.dumps(command)
        logger.info("[%s] Setting %s K-profiles in batch", self.serial_number, len(filament_entries))
        logger.debug("[%s] K-profile SET batch command: %s", self.serial_number, command_json)
        self._pending_cali_acks[seq] = None
        self._client.publish(self.topic_publish, command_json, qos=1)
        return seq

    def delete_kprofile(
        self,
        cali_idx: int,
        filament_id: str,
        nozzle_id: str,
        nozzle_diameter: str = "0.4",
        extruder_id: int = 0,
        nozzle_pos: int | None = None,
        nozzle_sn: str | None = None,
    ) -> str | None:
        """Delete a K-profile from the printer.

        Single BS-parity ``extrusion_cali_del`` shape for every printer
        model. BambuStudio ``MachineObject::command_delete_pa_calibration``
        (DeviceManager.cpp:1905) sends one fixed payload —
        ``extruder_id`` · ``nozzle_id`` · ``filament_id`` · ``cali_idx`` ·
        ``nozzle_diameter`` — with no model branch and no ``setting_id``.
        The old code had an ``is_dual_nozzle`` serial-prefix branch and
        leaked ``setting_id`` into the non-dual branch; both were empirical
        guesses that diverged from upstream.

        BS also appends ``nozzle_pos`` / ``nozzle_sn`` when the row names a
        hotend (``nozzle_pos_id >= 0``, ``DeviceManager.cpp:2154-2170``) — a
        direct rack's row does; they are sent when given.

        Args:
            cali_idx: The calibration index (slot_id) of the profile to delete
            filament_id: Bambu filament identifier
            nozzle_id: Nozzle identifier (e.g., "HH00-0.4")
            nozzle_diameter: Nozzle diameter (e.g., "0.4")
            extruder_id: Extruder ID (0 or 1 for dual nozzle)

        Returns:
            The published ``sequence_id``, or ``None`` when nothing was sent.
            See :meth:`set_kprofile`.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot delete K-profile: not connected", self.serial_number)
            return None

        self._sequence_id += 1

        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "extrusion_cali_del",
                "sequence_id": seq,
                "extruder_id": extruder_id,
                "nozzle_id": nozzle_id,
                "filament_id": filament_id,
                "cali_idx": cali_idx,
                **_nozzle_pos_fields(nozzle_pos, nozzle_sn),
                "nozzle_diameter": nozzle_diameter,
            }
        }

        command_json = json.dumps(command)
        logger.info(f"[{self.serial_number}] Deleting K-profile: cali_idx={cali_idx}, filament={filament_id}")
        logger.debug("[%s] K-profile DELETE command: %s", self.serial_number, command_json)
        self._pending_cali_acks[seq] = None
        # Use QoS 1 for reliable delivery (at least once)
        self._client.publish(self.topic_publish, command_json, qos=1)
        return seq

    # BS ``AIR_FUN`` (DevFan.h). Only the ids we can act on are named; the parser
    # keeps whatever the printer sends, named or not.
    AIRDUCT_PART_COOLING = 1  # FAN_COOLING_0_AIRDOOR — part cooling
    AIRDUCT_PART_AUX_0 = 2  # FAN_REMOTE_COOLING_0_IDX
    AIRDUCT_PART_CHAMBER = 3  # FAN_CHAMBER_0_IDX — "Exhaust" on P2S/X2D
    AIRDUCT_PART_AUX_1 = 10  # FAN_REMOTE_COOLING_1_IDX — the second aux kit

    @staticmethod
    def _bits(value: int, start: int, count: int) -> int:
        """BS ``MachineObject::get_flag_bits`` — ``(value >> start) & mask``."""
        return (int(value) >> start) & ((1 << count) - 1)

    def _parse_airduct_parts(self, airduct: dict) -> None:
        """Mirror ``device.airduct`` — BS ``DevFan::ParseV3_0`` parity.

        The second auxiliary fan exists **only** here. It is never mirrored into
        a flat ``big_fanX_speed`` field, which is the whole reason it was
        invisible: every consumer read the flat fields.

        Encoding, taken from BS rather than guessed:

        * ``id`` low 4 bits = type (0 fan, 1 air door), bits 4-11 = the part id.
          So the raw ``160`` is part **10**, not 160.
        * ``state`` — **low 8 bits**. The upper bits carry something else, and
          reading the whole word gives a "speed" in the thousands.
        * ``range`` — low 16 bits start, high 16 bits end. The part states its
          own allowed range, so clamping does not need a table.

        ⚠️ **Absent ``parts`` means "this frame did not say", not "no fans".**
        Bambu sends diff pushes constantly; clearing on a frame that simply
        omits the key would retract a fan kit and make the tile flicker. Same
        latching reasoning as the nozzle-flow-type flags.
        """
        if not isinstance(airduct, dict):
            return
        if "subMode" in airduct:
            _hold = self.state.printer_settings_hold.get("airduct_sub_mode")
            if _hold is None or (time.time() - _hold) >= 3.0:
                try:
                    self.state.airduct_sub_mode = int(airduct["subMode"])
                except (TypeError, ValueError):
                    pass

        modes = airduct.get("modeList")
        if isinstance(modes, list) and modes:
            parsed_modes: dict[int, dict] = {}
            for entry in modes:
                if not isinstance(entry, dict) or "modeId" not in entry:
                    continue
                try:
                    mode_id = int(entry["modeId"])
                except (TypeError, ValueError):
                    continue
                # ``ctrl`` / ``off`` carry raw ids, shifted the same way as a
                # part's — BS applies ``>> 4`` to each.
                parsed_modes[mode_id] = {
                    key: [self._bits(v, 4, 8) for v in entry.get(key, []) if isinstance(v, int)]
                    for key in ("ctrl", "off")
                }
            self.state.airduct_modes = parsed_modes

        parts = airduct.get("parts")
        if not isinstance(parts, list) or not parts:
            return
        parsed: dict[int, dict] = {}
        for part in parts:
            if not isinstance(part, dict) or "id" not in part:
                continue
            try:
                raw_id = int(part["id"])
                state = int(part.get("state", 0))
                rng = int(part.get("range", 0))
            except (TypeError, ValueError):
                continue
            parsed[self._bits(raw_id, 4, 8)] = {
                "type": self._bits(raw_id, 0, 4),
                "func": part.get("func"),
                "state": self._bits(state, 0, 8),
                "range_start": self._bits(rng, 0, 16),
                "range_end": self._bits(rng, 16, 16),
            }
        if parsed:
            self.state.airduct_parts = parsed

    def _latch_flow_type_flags(self, print_data: dict) -> None:
        """The live half of BS's nozzle-flow-type capability (#1748).

        ``is_enable_np`` — ``MachineObject::check_enable_np`` — is "the push
        carries the new-protocol quartet". ``has_extra_flow_type`` is "a nozzle
        frame also carried ``flag3``". Their OR is what
        ``is_nozzle_flow_type_supported()`` returns.

        Both latch true and are never cleared. BS re-evaluates ``is_enable_np``
        on each full parse; our pushes are frequently partial, so re-evaluating
        would let a frame carrying only ``gcode_state`` retract a capability the
        printer has, and the Flow Type field would appear and disappear as frames
        arrive. A capability is a property of the printer, not of one message.
        """
        if not self.state.enable_np and all(k in print_data for k in ("cfg", "fun", "aux", "stat")):
            self.state.enable_np = True
        if not self.state.has_extra_flow_type and all(
            k in print_data for k in ("nozzle_diameter", "nozzle_type", "flag3")
        ):
            self.state.has_extra_flow_type = True

    def _latch_ams_np(self, print_data: dict) -> None:
        """BS ``is_enable_ams_np``: ``flag3`` bit 9, latched like the flags above."""
        if self.state.enable_ams_np:
            return
        flag3 = print_data.get("flag3")
        if isinstance(flag3, int) and not isinstance(flag3, bool) and (flag3 >> 9) & 1:
            self.state.enable_ams_np = True

    def _route_ack(self, print_data: dict) -> None:
        """Deliver an ``extrusion_cali_set`` / ``_del`` verdict to its waiter.

        Lifted out of ``_update_state`` so it can be reached from a test without
        building a whole status payload — the block it replaces sat several
        hundred lines into that method, which is why nothing covered it.

        Runs on the MQTT thread. Assignment into a dict is atomic under the GIL
        and ``await_cali_ack`` only reads, so no lock is needed here.
        """
        # INFO, not DEBUG: this is the printer's verdict on a write the user just
        # made, and while it sat at DEBUG the one line explaining a failed save
        # was absent from every support bundle. Same reasoning that put
        # ams_filament_drying at INFO.
        _log_command_verdict(self.serial_number, print_data)
        # This connection answers K writes — whoever sent the write. Read by
        # ``answers_cali_writes``; a new connection has a new generation.
        self._cali_ack_generation = getattr(self.state, "connection_generation", None)
        ack_seq = str(print_data.get("sequence_id", ""))
        # Only fill a slot somebody is waiting on. Writing every ack into the
        # dict would make it grow for the lifetime of the process.
        if ack_seq in self._pending_cali_acks:
            self._pending_cali_acks[ack_seq] = print_data

    @property
    def answers_cali_writes(self) -> bool:
        """Whether THIS connection has answered an ``extrusion_cali_set`` / ``_del``.

        Some firmware never answers one; there a missing answer says nothing
        and is not worth reporting. Only where an answer has been seen is its
        absence "sent, not confirmed".
        """
        seen = getattr(self, "_cali_ack_generation", None)
        return seen is not None and seen == getattr(self.state, "connection_generation", None)

    async def await_cali_ack(self, sequence_id: str | None, timeout: float = 3.0) -> tuple[bool, str]:
        """Wait for the printer's verdict on a K-profile write.

        ``extrusion_cali_set`` / ``extrusion_cali_del`` are answered with
        ``result`` and, on failure, ``reason`` — echoing the ``sequence_id`` the
        write was published under, so an answer can be attributed to the write
        that caused it rather than to whichever write was most recent.

        **Silence is success.** A printer that never answers must not turn every
        save into an error: no answer is not evidence of refusal, and some
        firmware simply does not send one. Only an explicit non-success verdict
        is reported as a failure — which is why this can be gated on at all, and
        why the ``tray_id`` fix had to come first (see :meth:`set_kprofile`).

        Polls rather than waiting on an Event: the writers are synchronous and
        called from the request thread, so there is no loop-safe place to create
        one, and a 3 s ceiling at 50 ms costs at most 60 wake-ups on the slowest
        path. ``get_kprofiles`` uses an Event because it is async throughout.

        Returns ``(ok, detail)``; ``detail`` carries the printer's own reason.
        A caller that must tell an answered success from silence asks
        :meth:`await_cali_verdict`.
        """
        ok, detail, _confirmed = await self.await_cali_verdict(sequence_id, timeout)
        return ok, detail

    async def await_cali_verdict(self, sequence_id: str | None, timeout: float = 3.0) -> tuple[bool, str, bool]:
        """:meth:`await_cali_ack`, plus whether the printer ANSWERED at all.

        ``(ok, detail, confirmed)``. Silence is still ``ok`` — that rule stands —
        but it is ``confirmed=False``: an unanswered write and a confirmed one
        used to be indistinguishable to the operator and in the audit
        (upstream f45cc599f).
        """
        if not sequence_id:
            return True, "", False
        try:
            deadline = asyncio.get_running_loop().time() + timeout
            while asyncio.get_running_loop().time() < deadline:
                ack = self._pending_cali_acks.get(sequence_id)
                if ack is not None:
                    result = str(ack.get("result", "")).lower()
                    if result in ("success", "ok", ""):
                        return True, "", True
                    reason = str(ack.get("reason", "") or "").strip()
                    return False, reason or result, True
                await asyncio.sleep(0.05)
            logger.debug("[%s] No cali ack for seq=%s within %ss", self.serial_number, sequence_id, timeout)
            return True, "", False
        finally:
            # Only this write's slot. Clearing the dict would drop the verdicts
            # other in-flight writes are still waiting on.
            self._pending_cali_acks.pop(sequence_id, None)

    # =========================================================================
    # Printer Control Commands
    # =========================================================================

    def pause_print(self) -> bool:
        """Pause the current print job."""
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot pause print: not connected", self.serial_number)
            return False

        command = {"print": {"command": "pause", "sequence_id": "0"}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] Sent pause print command", self.serial_number)
        return True

    def resume_print(self) -> bool:
        """Resume a paused print job."""
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot resume print: not connected", self.serial_number)
            return False

        command = {"print": {"command": "resume", "sequence_id": "0"}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] Sent resume print command", self.serial_number)
        return True

    def _clear_device_busy(self, print_error: int) -> None:
        """Take "device is busy" off a printer that is busy printing.

        Not shown, not counted, not notified — the caller skips the append, so
        this fault never enters ``state.hms_errors`` and every reader downstream
        is fed by that one list.

        ⚠️ **The log line is the investigation.** Suppressing this was held back
        precisely because the notification was the only signal by which the code
        was ever noticed (vault: "Device busy прилітає після реконекту"). It
        moves here rather than disappearing, at WARNING, with the payload
        logging beside it — a signal in a log the operator does not have to be
        woken by.

        ⚠️ Publishes directly rather than calling ``clear_hms_errors``: that one
        also empties ``state.hms_errors``, which would take a real, unrelated
        fault down with it.
        """
        now = time.time()
        if now - self._device_busy_cleared_at < _DEVICE_BUSY_CLEAR_INTERVAL:
            return
        self._device_busy_cleared_at = now

        logger.warning(
            "[%s] %s while printing (state=%s, print_error=0x%08X) — suppressed and cleared on the printer",
            self.serial_number,
            _DEVICE_BUSY_CODE,
            self.state.state,
            print_error,
        )
        if not self._client or not self.state.connected:
            return
        command = {"print": {"command": "clean_print_error", "sequence_id": "0"}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)

    # ── Hiding stack entries (services/hms_mute) ──────────────────────────
    #
    # The firmware owns ``hms[]``; an entry it keeps re-sending cannot be cleared
    # from here. The operator can hide ONE entry on ONE printer, by its full
    # 16-char code, for as long as the printer keeps reporting it. Hidden entries
    # move from ``state.hms_errors`` to ``state.hms_muted`` so every reader of
    # the first list goes quiet together and the modal can still show them.

    def _split_hms_by_mute(self) -> None:
        """Re-partition the current stack entries by the mute set, expiring nothing."""
        entries = list(self.state.hms_errors) + list(self.state.hms_muted)
        self.state.hms_muted = [e for e in entries if e.full_code in self.muted_hms_codes]
        self.state.hms_errors = [e for e in entries if e.full_code not in self.muted_hms_codes]

    def _apply_hms_mutes_after_rebuild(self) -> None:
        """After ``hms[]`` was rebuilt from a push: let go of every mute whose
        entry the printer no longer reports, then hide the rest.

        ⚠️ Only here, on a push that carries the stack — a push without it says
        nothing about what the printer still holds. Expiry is what makes the
        same code later a NEW incident that is shown again."""
        if not self.muted_hms_codes:
            self.state.hms_muted = []
            return
        present = {e.full_code for e in self.state.hms_errors if len(e.full_code or "") == 16}
        gone = self.muted_hms_codes - present
        if gone:
            self.muted_hms_codes -= gone
            logger.info(
                "[%s] Hidden HMS entries left the stack — no longer hidden: %s", self.serial_number, sorted(gone)
            )
            if self.on_hms_mute_expired is not None:
                try:
                    self.on_hms_mute_expired(gone)
                except Exception as e:  # noqa: BLE001 — bookkeeping must never break a status push
                    logger.warning("[%s] on_hms_mute_expired failed: %s", self.serial_number, e)
        self.state.hms_muted = [e for e in self.state.hms_errors if e.full_code in self.muted_hms_codes]
        self.state.hms_errors = [e for e in self.state.hms_errors if e.full_code not in self.muted_hms_codes]

    def set_muted_hms_codes(self, codes: set[str]) -> None:
        """Replace the mute set (what the manager loaded from the DB) and re-split now."""
        self.muted_hms_codes = {c.upper() for c in codes if len(c or "") == 16}
        self._split_hms_by_mute()

    def mute_hms(self, full_code: str) -> bool:
        """Hide a stack entry at once, without waiting for the next push. False for anything but a 16-char code."""
        code = (full_code or "").upper()
        if len(code) != 16:
            return False
        self.muted_hms_codes.add(code)
        self._split_hms_by_mute()
        return True

    def unmute_hms(self, full_code: str) -> bool:
        self.muted_hms_codes.discard((full_code or "").upper())
        self._split_hms_by_mute()
        return True

    def clear_hms_errors(self) -> bool:
        """Clear HMS/print errors on the printer and locally."""
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot clear HMS errors: not connected", self.serial_number)
            return False

        command = {"print": {"command": "clean_print_error", "sequence_id": "0"}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.hms_errors = []
        self.state.hms_array_reported = False
        self.state.hms_scalar_reported = False
        logger.info("[%s] Sent clear HMS errors command", self.serial_number)
        return True

    def execute_hms_action(self, print_error: str, action: str, job_id: str | None = None) -> bool:
        """Dispatch the user's choice from the HMS-error modal as a printer command.

        Args:
            print_error: Canonical hex identifier for the fault — 8 chars for the
                32-bit `print_error` path, 16 chars for the 64-bit `hms[]` path
                (HMSError.full_code). Converted to its DECIMAL string form for the
                `ignore` / `idle_ignore` commands' `err` field, which is what the
                firmware compares against the active fault (BambuStudio passes
                `std::to_string(int m_error_code)`, i.e. decimal — matching `"05008051"`
                against int 0x05008051 = 83918929 was the pre-#1869 silent-rejection).
                resume / stop keep BambuStudio's plain shape (user-confirmed working).
            action: One of HMSAction's string values.
            job_id: The `subtask_id` snapshotted onto the HMSError at parse-time.
                Required by BambuStudio's `command_hms_ignore` shape; empty string is
                the no-job-id sentinel.

        Returns False when the MQTT client is offline or when `action` is unknown so
        the route surfaces it as a 4xx rather than a silent no-op.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot execute HMS action: not connected", self.serial_number)
            return False

        # Always re-push the full state after a command so the modal's underlying
        # status query reflects the new error list (or absence) on the next tick.
        def publish(payload: dict):
            self._client.publish(self.topic_publish, json.dumps(payload), qos=1)
            self._client.publish(
                self.topic_publish, json.dumps({"pushing": {"command": "pushall", "sequence_id": "0"}}), qos=1
            )

        # BambuStudio's `err` field is the DECIMAL string of the error code's int
        # value (DeviceErrorDialog.cpp passes `std::to_string(m_error_code)` to every
        # command_hms_* call). Our route hands us the hex string — convert. Falls back
        # to the raw input if it isn't parseable so the firmware can reject it and the
        # route can surface 502 instead of us raising ValueError mid-dispatch.
        try:
            err_decimal = str(int(print_error, 16))
        except ValueError:
            err_decimal = print_error

        def hms_resume():
            # Plain resume — verified against the user's H2D/H2S to leave PAUSE cleanly
            # for "Problem Solved and Resume". BambuStudio's command_hms_resume carries
            # err/param/job_id, but the plain shape is confirmed working and changing it
            # without a field test risks regressing a path the user relies on.
            publish({"print": {"command": "resume", "param": "", "sequence_id": "0"}})

        def hms_stop():
            # Same as hms_resume — plain shape, user-confirmed working for "Stop Printing".
            publish({"print": {"command": "stop", "param": "", "sequence_id": "0"}})

        def hms_ignore_command():
            # BambuStudio's `command_hms_ignore` (DeviceManager.cpp:1450) — what the
            # "Ignore this and Resume" button actually publishes. Distinct from
            # `idle_ignore`: this command has the firmware suppress the next re-check of
            # the named fault AND resume the paused print in one operation. The previous
            # code redirected IGNORE_RESUME to a plain `resume`, which is why a wrong-plate
            # HMS came back 1-2 s later — `resume` means "re-check normally" so the
            # firmware re-detected the wrong plate and re-paused with the same code
            # (#1869). BambuStudio routes IGNORE_NO_REMINDER_NEXT_TIME /
            # DONT_REMIND_NEXT_TIME to this same command — the "don't remind" half is the
            # firmware's job.
            publish(
                {
                    "print": {
                        "command": "ignore",
                        "err": err_decimal,
                        "param": "reserve",
                        "job_id": job_id or "",
                        "sequence_id": "0",
                    }
                }
            )

        def hms_idle_ignore(persistent: bool = False):
            # `idle_ignore` is BambuStudio's "dismiss this warning without resuming"
            # command (`command_hms_idle_ignore`, DeviceManager.cpp:1424). type=0
            # dismisses once, type=1 suppresses the same warning permanently. Used by
            # NO_REMINDER_NEXT_TIME, which BambuStudio dispatches via
            # `command_hms_idle_ignore(..., 0)` — NOT the resume-bearing `ignore` command.
            publish(
                {
                    "print": {
                        "command": "idle_ignore",
                        "err": err_decimal,
                        "type": 1 if persistent else 0,
                        "sequence_id": "0",
                    }
                }
            )

        def ams_control(param: str):
            publish({"print": {"command": "ams_control", "param": param, "sequence_id": "0"}})

        def clean_print_error():
            # Matches the existing clear_hms_errors shape — Bambu does not expect
            # print_error in the body; the command clears whatever dialog is active.
            publish({"print": {"command": "clean_print_error", "sequence_id": "0"}})

        def uiop_close():
            # `err` is the 8-char hex short code, uppercased to match BambuStudio.
            publish(
                {
                    "system": {
                        "command": "uiop",
                        "name": "print_error",
                        "action": "close",
                        "source": 1,
                        "type": "dialog",
                        "err": print_error.upper(),
                        "sequence_id": "0",
                    }
                }
            )

        match action:
            case (
                HMSAction.RESUME_PRINTING
                | HMSAction.RESUME_PRINTING_DEFECTS
                | HMSAction.RESUME_PRINTING_PROBELM_SOLVED
                | HMSAction.PROBLEM_SOLVED_RESUME
                | HMSAction.FILAMENT_LOAD_RESUME
                | HMSAction.PROCEED
            ):
                hms_resume()

            case HMSAction.STOP_PRINTING:
                hms_stop()

            case HMSAction.IGNORE_RESUME | HMSAction.IGNORE_NO_REMINDER_NEXT_TIME | HMSAction.DONT_REMIND_NEXT_TIME:
                # All three map to BambuStudio's `command_hms_ignore`
                # (DeviceErrorDialog.cpp:596-602) — resume + suppress-next-check in one.
                # The "no reminder next time" half is the firmware's responsibility, so
                # the wire shape is identical for all three.
                hms_ignore_command()

            case HMSAction.NO_REMINDER_NEXT_TIME:
                # BambuStudio dispatches NO_REMINDER_NEXT_TIME via
                # `command_hms_idle_ignore` with type=0 (DeviceErrorDialog.cpp:588-590) —
                # dismisses the dialog without resuming. Distinct from the IGNORE_* group.
                hms_idle_ignore(persistent=False)

            case HMSAction.FILAMENT_EXTRUDED | HMSAction.DBL_CHECK_DONE:
                ams_control("done")

            case (
                HMSAction.RETRY_FILAMENT_EXTRUDED
                | HMSAction.CONTINUE
                | HMSAction.RETRY_PROBLEM_SOLVED
                | HMSAction.DBL_CHECK_RETRY
            ):
                ams_control("resume")

            case HMSAction.ABORT:
                ams_control("abort")

            case HMSAction.AMS_RESUME_REMIND:
                # BS62 DeviceErrorDialog: command_ams_control("resume") with mc_remind_disable — resume,
                # and the AMS stops reminding of this (DeviceManager command_ams_control options).
                publish(
                    {
                        "print": {
                            "command": "ams_control",
                            "param": "resume",
                            "mc_remind_disable": True,
                            "sequence_id": "0",
                        }
                    }
                )

            case HMSAction.OK_BUTTON:
                clean_print_error()

            case HMSAction.DBL_CHECK_OK:
                clean_print_error()
                uiop_close()

            case HMSAction.DBL_CHECK_RESUME:
                # Plain resume — not HMS-aware, no err/job_id.
                publish({"print": {"command": "resume", "param": "", "sequence_id": "0"}})

            case HMSAction.REFRESH_NOZZLE:
                publish({"print": {"command": "refresh_nozzle", "sequence_id": "0"}})

            case HMSAction.TURN_OFF_FIRE_ALARM:
                publish({"print": {"command": "buzzer_ctrl", "mode": 0, "sequence_id": "0"}})

            case HMSAction.STOP_DRYING:
                publish({"print": {"command": "auto_stop_ams_dry", "sequence_id": "0"}})

            case HMSAction.DISABLE_PURIFICATION:
                publish({"print": {"command": "close_air_filt", "sequence_id": "0"}})

            case _ if action in HMS_UI_ONLY_ACTIONS:
                # UI-only actions — the printer's own screen handles these; the modal
                # still surfaces them so the user has parity with Studio.
                #
                # ⚠️ Nothing is published here, which the CALLER has to know:
                # ``/hms/action`` proves a command landed by waiting for the
                # pushall every published command provokes. With no publish there
                # is no pushall, so an idle printer answered nothing and the route
                # returned **502 "printer did not acknowledge"** for an action that
                # was never meant to reach it — and when a status happened to
                # arrive for unrelated reasons, it reported "Action sent to
                # printer", which is equally untrue. See ``HMS_UI_ONLY_ACTIONS``.
                pass

            case _:
                logger.warning("[%s] Unknown HMS action '%s'", self.serial_number, action)
                return False

        logger.info("[%s] Executed HMS action '%s' (err=%s)", self.serial_number, action, print_error)
        return True

    def skip_objects(self, object_ids: list[int]) -> bool:
        """Skip specific objects during a print.

        This command tells the printer to skip printing the specified objects.
        The object IDs come from the slice_info.config file in the 3MF.

        Args:
            object_ids: List of identify_id values from slice_info.config

        Returns:
            True if command was sent, False otherwise
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot skip objects: not connected", self.serial_number)
            return False

        if self.state.state != "RUNNING" and self.state.state != "PAUSE":
            logger.warning(
                f"[{self.serial_number}] Cannot skip objects: printer not printing (state={self.state.state})"
            )
            return False

        if not object_ids:
            logger.warning("[%s] Cannot skip objects: no object IDs provided", self.serial_number)
            return False

        # Validate all IDs are integers
        try:
            obj_list = [int(oid) for oid in object_ids]
        except (ValueError, TypeError) as e:
            logger.warning("[%s] Invalid object IDs: %s", self.serial_number, e)
            return False

        self._sequence_id += 1
        command = {"print": {"sequence_id": str(self._sequence_id), "command": "skip_objects", "obj_list": obj_list}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] Sent skip_objects command: %s", self.serial_number, obj_list)

        # Deliberately NOT recorded into state here. ``skipped_objects`` is what
        # the printer says it is skipping, and the only writer is the ``s_obj``
        # branch — BS holds the same line (``m_partskip_ids`` is filled from
        # ``s_obj`` and from nothing else).
        #
        # Writing our own request in first made the state say "skipped" the
        # instant we asked. Firmware can decline: the object may already be
        # finished, the print may have ended between the click and the publish,
        # or the plate may carry no object labels at all. A declined skip then
        # showed as done, and it stayed that way — the echo that would correct
        # it is a *diff* against what we hold, and we had already written the
        # wrong answer into the thing it diffs against.
        #
        # The callback still fires, from that same branch, when the printer
        # confirms. Later than before, and true.
        return True

    def _notify_skipped_objects_changed(self) -> None:
        """Hand the current skipped-object list to the callback, if one is set.

        Never let a consumer's failure reach the MQTT parse loop: this runs on
        the paho network thread, where an exception would take the callback
        chain down mid-status and leave the rest of the payload unparsed.
        """
        if not self.on_skipped_objects_changed:
            return
        try:
            self.on_skipped_objects_changed(list(self.state.skipped_objects))
        except Exception as e:  # noqa: BLE001 — see the docstring
            logger.warning("[%s] on_skipped_objects_changed callback failed: %s", self.serial_number, e)

    def send_gcode(self, gcode: str) -> bool:
        """Send G-code command(s) to the printer.

        Multiple commands can be separated by newlines.

        Args:
            gcode: G-code command(s) to send

        Returns:
            True if paho accepted the publish, False otherwise
        """
        return self._publish_gcode(gcode) is not None

    def send_gcode_awaiting_ack(self, gcode: str, event: threading.Event, result: dict) -> str | None:
        """``send_gcode`` for a caller that waits for the printer's answer; returns the sequence id or None.

        The ACK listener is registered under the command's own sequence id BEFORE the publish: the
        answer arrives on paho's thread and can beat the return of ``publish``, and a listener
        registered after it would miss an answer that already came. A refused publish removes the
        listener again.
        """
        return self._publish_gcode(gcode, ack=(event, result))

    def _publish_gcode(self, gcode: str, ack: tuple[threading.Event, dict] | None = None) -> str | None:
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send G-code: not connected", self.serial_number)
            return None

        self._sequence_id += 1
        seq = str(self._sequence_id)
        if ack is not None:
            self._ack_listeners[seq] = ack
        command = {"print": {"command": "gcode_line", "param": gcode, "sequence_id": seq}}
        info = self.send_command(command)
        rc = getattr(info, "rc", None)
        if rc != mqtt.MQTT_ERR_SUCCESS:
            # ⚠️ Not sent is not "sent later". paho queues a QoS 1 publish it could not
            # hand to the socket (rc 4, no connection), and the connect handler drains
            # that queue — so the command would never arrive; were it to, it would be a
            # command delivered after its moment. Withdraw it now and say so.
            mid = getattr(info, "mid", None)
            if mid is not None:
                _drop_queued_message(self._client, mid)
            if ack is not None:
                self._ack_listeners.pop(seq, None)
            logger.warning("[%s] G-code not sent (seq=%s, rc=%s): %s...", self.serial_number, seq, rc, gcode[:50])
            return None
        # Remember which paho packet carries this sequence, so the printer's own
        # acknowledgement can retire it from the retry queue. Bounded: one entry
        # per in-flight command, removed on its ACK and cleared on connect.
        mid = getattr(info, "mid", None)
        if mid is not None:
            self._mid_by_sequence[seq] = mid
        logger.debug("[%s] Sent G-code (seq=%s): %s...", self.serial_number, seq, gcode[:50])
        return seq

    def register_ack_listener(self, seq_id: str, event: threading.Event, result: dict):
        """Register a one-shot ACK listener for a gcode_line command.

        When the printer responds with result for this sequence_id,
        result["success"] and result["reason"] are set and event is signaled.
        """
        self._ack_listeners[seq_id] = (event, result)

    def temperature_limits(self) -> dict[str, tuple[int, int]]:
        """What this machine's three heaters will accept.

        One answer serving the clamp below and the status snapshot the UI bounds
        its inputs with — two readings of the same rule is how they drift apart,
        and the one that drifts is always the one nobody is looking at.
        """
        from backend.app.utils.temperature_limits import limits_for

        return limits_for(self.model, self.state)

    def set_bed_temperature(self, target: int) -> bool:
        """Set the bed target temperature.

        ⚠️ Which command carries it is not ours to choose — BS's
        ``command_set_bed`` branches on ``m_support_mqtt_bet_ctrl`` (``fun``
        bit 39): a JSON ``set_bed_temp`` where the machine offers it, ``M140``
        where it does not. We sent ``M140`` unconditionally, which is the legacy
        half of a two-way split.

        Args:
            target: Target temperature in Celsius (0 to turn off)

        Returns:
            True if command was sent, False otherwise
        """
        from backend.app.utils.temperature_limits import clamp_target

        target = clamp_target(int(target), self.temperature_limits()["bed"])

        if not self.state.print_option_support.get("mqtt_bed_ctrl"):
            return self.send_gcode(f"M140 S{target}")

        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set bed temperature: not connected", self.serial_number)
            return False

        self._sequence_id += 1
        command = {
            "print": {
                "command": "set_bed_temp",
                "temp": target,
                "sequence_id": str(self._sequence_id),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        return True

    def set_nozzle_temperature(self, target: int, extruder_index: int = 0) -> bool:
        """Set a nozzle's target temperature.

        ⚠️ Two commands again, and the split is by nozzle COUNT, not by the
        printer's age: BS sends the legacy ``M104`` only while the machine has a
        single extruder (``TEMP_OF_NORMAL_TYPE``), and ``set_nozzle_temp`` with
        an explicit ``extruder_index`` as soon as there are two — the deputy
        nozzle has no ``M104`` form at all, since the g-code cannot name which
        one it means.

        Args:
            target: Target temperature in Celsius (0 to turn off)
            extruder_index: 0 = main, 1 = deputy. Ignored on single-nozzle
                machines, which have only one thing it could mean.

        Returns:
            True if command was sent, False otherwise
        """
        from backend.app.utils.temperature_limits import clamp_target

        target = clamp_target(int(target), self.temperature_limits()["nozzle"])

        # BS asks ``GetTotalExtderCount()``, which is the live report. We keep
        # the model as a second opinion because ours starts False and only turns
        # true once ``device.extruder.info`` has arrived — and a dual-nozzle
        # machine that has not sent it yet would otherwise take the ``M104``
        # path, where "which nozzle" cannot be said at all.
        from backend.app.utils.printer_models import is_dual_nozzle_model

        if extruder_index == 0 and not (self._is_dual_nozzle or is_dual_nozzle_model(self.model)):
            return self.send_gcode(f"M104 S{target}")

        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set nozzle temperature: not connected", self.serial_number)
            return False

        self._sequence_id += 1
        command = {
            "print": {
                "command": "set_nozzle_temp",
                "extruder_index": int(extruder_index),
                "target_temp": target,
                "sequence_id": str(self._sequence_id),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        return True

    def set_chamber_temperature(self, target: int) -> bool:
        """Set the chamber target temperature.

        Args:
            target: Target temperature in Celsius (0 to turn off heating)

        Returns:
            True if command was sent, False otherwise
        """
        # BS ``DevChamber::CtrlSetChamberTemp`` — a JSON command, not g-code:
        #     {"print": {"command": "set_ctt", "ctt_val": <int>, "sequence_id": …}}
        # gated on ``SupportChamberEdit()``, i.e. the same models our
        # ``supports_chamber_heater`` now answers from ``support_chamber_temp_edit``.
        #
        # We sent ``M141 S<n>`` over ``gcode_line``. ⚠️ Whether that ever worked
        # is UNVERIFIED in both directions — we have no chamber-heated machine
        # here, and the often-quoted evidence (BS gating M141 on
        # ``!is_BBL_Printer()``) is about the g-code the SLICER generates for a
        # print, not about a live command, which is a different context. What is
        # certain is that ``set_ctt`` is what BS sends live, so that is what we
        # send. Two commands for one setpoint would be a second source of truth.
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set chamber temperature: not connected", self.serial_number)
            return False

        from backend.app.utils.temperature_limits import clamp_target

        target = clamp_target(int(target), self.temperature_limits()["chamber"])

        self._sequence_id += 1
        command = {
            "print": {
                "command": "set_ctt",
                "ctt_val": int(target),
                "sequence_id": str(self._sequence_id),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        result = True
        # Track chamber target locally (MQTT reports encoded values that need filtering)
        if result:
            self.state.temperatures["chamber_target"] = float(target)
            self.state.temperatures["_chamber_target_set_time"] = time.time()
            # Update heating state immediately based on new target
            current_temp = self.state.temperatures.get("chamber", 0)
            self.state.temperatures["chamber_heating"] = target > 0 and current_temp < target
            logger.info(
                f"[{self.serial_number}] Tracking chamber target locally: {target}°C (heating={self.state.temperatures['chamber_heating']})"
            )
        return result

    def set_print_speed(self, mode: int) -> bool:
        """Set the print speed mode.

        Args:
            mode: Speed mode (1=silent, 2=standard, 3=sport, 4=ludicrous)

        Returns:
            True if command was sent, False otherwise
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set print speed: not connected", self.serial_number)
            return False

        if mode not in (1, 2, 3, 4):
            logger.warning("[%s] Invalid speed mode: %s", self.serial_number, mode)
            return False

        command = {"print": {"command": "print_speed", "param": str(mode), "sequence_id": "0"}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] Set print speed mode to %s", self.serial_number, mode)
        return True

    def _percent_from_gear(self, value) -> int | None:
        """A named fan field as a percentage, the way BS reads it.

        ``DevFan::ParseV1_0``: ``round(floor(v / 1.5) * 25.5)`` maps the raw
        0-15 field onto 0-255 — which is eleven distinct steps, not sixteen.
        Divided back down, the percentage is simply ``floor(v / 1.5) * 10``.

        ⚠️ Our old linear ``v * 100 / 15`` disagreed on **ten of the sixteen**
        raw values, and one disagreement mattered: raw ``1`` is **0 %** in BS —
        the fan is off — and was shown as 7 %, i.e. running.

        ⚠️ A value above 15 is not silently re-scaled. The previous code treated
        anything up to 255 as already-a-percentage, which is what made ``10``
        ambiguous. BS has no such branch; if hardware really sends a wider range
        here we want to find out from the log rather than by a wrong reading.
        """
        if value is None:
            return None
        try:
            raw = int(value)
        except (TypeError, ValueError):
            return None
        if raw > 15:
            if not getattr(self, "_wide_fan_field_logged", False):
                logger.warning(
                    "[%s] fan field out of the 0-15 range BS expects: %s — clamping", self.serial_number, raw
                )
                self._wide_fan_field_logged = True
            return 100
        return int(max(0, raw) / 1.5) * 10

    def set_airduct_mode(self, mode: str | int, submode: int = -1) -> bool:
        """Set the air-duct mode, and optionally its sub-mode.

        BS ``DevFan::command_control_air_duct``::

            {"print": {"command": "set_airduct", "modeId": <id>, "submode": <n>}}

        ``mode`` accepts the numeric BS id, which is what the printer reports in
        its own ``modeList`` and therefore the only thing worth sending. The
        legacy ``"cooling"`` / ``"heating"`` strings are still understood because
        ``services/preheat.py`` speaks in those terms — it chooses a mode from
        the filament, not from a list the user picked.

        ``submode`` is the "Filter" toggle and belongs to the cooling mode alone
        (BS ``UpdatePartSubMode``): ``1`` on, ``0`` off, ``-1`` unchanged. It
        redirects one fan to filtering, which costs cooling — hence its own
        warning in BS, and hence the caller decides, not this method.

        This publishes; it does not judge. Which modes exist, whether a print is
        running and whether the sub-mode applies are the route's questions —
        the same split as :meth:`set_fan_speed`.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set airduct mode: not connected", self.serial_number)
            return False

        if isinstance(mode, str):
            mode_id = AIRDUCT_COOLING_FILT if mode == "cooling" else AIRDUCT_HEATING_INTERNAL_FILT
        else:
            mode_id = int(mode)

        self._sequence_id += 1
        command = {
            "print": {
                "command": "set_airduct",
                "modeId": mode_id,
                "submode": int(submode),
                "sequence_id": str(self._sequence_id),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)

        # Show the new mode at once, and hold off the push already in flight —
        # it still carries the OLD one, and letting it land would snap the
        # selection back a moment after the click. Same three-second contract as
        # every other setting here (``printer_settings_hold``).
        #
        # ⚠️ This is an optimistic write, which elsewhere in this file is a
        # defect — but only where nothing could ever refute it. Here the hold
        # EXPIRES and the printer's own ``modeCur`` wins from then on, so a
        # refused command corrects itself within seconds instead of standing
        # forever. The bounded window is the whole difference.
        self.state.airduct_mode = mode_id
        self.state.printer_settings_hold["airduct_mode"] = time.time()
        if submode != -1:
            self.state.airduct_sub_mode = int(submode)
            self.state.printer_settings_hold["airduct_sub_mode"] = time.time()

        logger.info(
            "[%s] set_airduct modeId=%s submode=%s seq=%s", self.serial_number, mode_id, submode, self._sequence_id
        )
        return True

    def set_fan_speed(self, part_id: int, percent: int) -> bool:
        """Set one airduct fan's speed, 0-100 %.

        **Which wire command depends on the printer, and BS decides it the same
        way** (``Widgets/FanControl.cpp::FanControlNew::command_control_fan``):

            if not is_enable_np or not supports airduct:  M106 P<id> S<0-255>
            else:                                         {"command": "set_fan",
                                                           "fan_index", "speed"}

        So a P2S or X2D — new protocol, airduct present — is driven with
        ``set_fan``, not with ``M106``. Upstream ports ``M106 P10`` here, taken
        from Bambu's machine *profile* gcode; that is what runs inside a print,
        not how the slicer's own control panel drives the fan live. We follow the
        live path, because that is the one this control is.

        ``is_enable_np`` is the flag the K-profile flow-type gate already latches
        — the same "new protocol" question, so there is one answer to it.

        The two protocols disagree about the scale as well: ``M106`` takes
        0-255, ``set_fan`` takes 0-100. Passing a percentage into the wrong one
        would be a fan at 40 % of the speed asked for, silently.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set fan speed: not connected", self.serial_number)
            return False

        if not airduct_fan_controllable(self.state, part_id):
            logger.warning(
                "[%s] Fan %s is forced off by airduct mode %s — command would be ignored",
                self.serial_number,
                part_id,
                self.state.airduct_mode,
            )
            return False

        part = airduct_parts_effective(self.state, self.model).get(part_id)
        # Clamp to the range the part declares, when it declares one — the part
        # states its own limits, so this needs no per-model table.
        low = int(part.get("range_start", 0)) if part else 0
        high = int(part.get("range_end", 100)) if part else 100
        if high <= low:
            low, high = 0, 100
        percent = max(low, min(high, int(percent)))

        self._sequence_id += 1
        if self.state.enable_np and self.state.airduct_parts:
            command = {
                "print": {
                    "command": "set_fan",
                    "fan_index": int(part_id),
                    "speed": percent,
                    "sequence_id": str(self._sequence_id),
                }
            }
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
            logger.info("[%s] set_fan part=%s speed=%s%%", self.serial_number, part_id, percent)
            return True

        # Old protocol: M106 takes 0-255, and BS **floors** rather than rounds —
        # ``floor(gear * 25.5)``, a gear being ten percent
        # (``FanControlNew::command_control_fan``). Rounding disagreed with it by
        # one unit on gears 1, 5 and 9.
        #
        # ⚠️ Integer arithmetic, and not ``int(percent * 2.55)``: 2.55 has no
        # exact binary form, so that evaluates 100 % to 254.999… and floors it to
        # **254** — wrong at precisely the value people reach for most. BS gets
        # away with a float because 25.5 *is* exactly representable (51/2).
        # ``percent * 51 // 20`` is the same number with no such trap, and it
        # matches BS on every percentage from 0 to 100, not only on gears.
        gcode = f"M106 P{int(part_id)} S{percent * 51 // 20}\n"
        command = {
            "print": {
                "command": "gcode_line",
                "param": gcode,
                "sequence_id": str(self._sequence_id),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] M106 P%s at %s%%", self.serial_number, part_id, percent)
        return True

    def set_chamber_light(self, on: bool) -> bool:
        """Turn chamber light on or off.

        Args:
            on: True to turn on, False to turn off

        Returns:
            True if command was sent, False otherwise
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set chamber light: not connected", self.serial_number)
            return False

        mode = "on" if on else "off"
        # Control both chamber lights (some printers like H2D have two)
        for led_node in ["chamber_light", "chamber_light2"]:
            self._sequence_id += 1
            command = {
                "system": {
                    "command": "ledctrl",
                    "led_node": led_node,
                    "led_mode": mode,
                    "led_on_time": 500,
                    "led_off_time": 500,
                    "loop_times": 0,
                    "interval_time": 0,
                    "sequence_id": str(self._sequence_id),
                }
            }
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] Set chamber lights %s (seq=%s)", self.serial_number, "on" if on else "off", self._sequence_id)
        return True

    def select_extruder(self, extruder: int) -> bool:
        """Select the active extruder for dual-nozzle printers (H2D).

        Args:
            extruder: Extruder index (0=right, 1=left for H2D)

        Returns:
            True if command was sent, False otherwise
        """
        if extruder not in (0, 1):
            logger.warning("[%s] Invalid extruder: %s", self.serial_number, extruder)
            return False

        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot switch extruder: not connected", self.serial_number)
            return False

        # H2D extruder switching via select_extruder command
        # Command format captured from OrcaSlicer:
        # {"print": {"command": "select_extruder", "extruder_index": 0, "sequence_id": "..."}}
        # extruder_index: 0 = RIGHT, 1 = LEFT
        self._sequence_id += 1
        command = {
            "print": {"command": "select_extruder", "extruder_index": extruder, "sequence_id": str(self._sequence_id)}
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info(
            "[%s] Sent select_extruder command: extruder_index=%s (0=right, 1=left)", self.serial_number, extruder
        )
        return True

    def home_axes(self, axes: str = "XYZ") -> bool:
        """Run the printer's full auto-home sequence.

        The ``axes`` argument is ignored: a bare ``G28`` is always sent so
        Bambu firmware runs its safe multi-step routine (park toolhead →
        home XY → home Z). Partial-axis variants like ``G28 Z`` skip the
        toolhead-park step and can crash the bed into the toolhead on H2C
        / H2D / H2S / X1 where Z-home moves the bed UP — upstream #1052.

        Machines that offer it get BS's ``back_to_center`` instead (``fun``
        bit 32) — the firmware's own homing routine, which is the same safe
        sequence asked for by name rather than by g-code.

        ⚠️ BS's g-code fallback is ``G28 X`` *while printing* and a bare ``G28``
        otherwise. We never send the partial form, and the divergence is safe
        only because ``/home-axes`` refuses outright during a print. If that
        guard is ever lifted, this becomes a live difference.
        """
        if self.state.print_option_support.get("mqtt_homing"):
            if not self._client or not self.state.connected:
                logger.warning("[%s] Cannot home: not connected", self.serial_number)
                return False
            self._sequence_id += 1
            command = {"print": {"command": "back_to_center", "sequence_id": str(self._sequence_id)}}
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
            return True

        return self.send_gcode("G28")

    def move_axis(self, axis: str, distance: float, speed: int | None = None) -> bool:
        """Jog one axis by a relative distance — BS ``DevAxis::Ctrl_Axis``.

        ``axis`` is "X", "Y", "Z" or "E"; ``distance`` is signed millimetres.
        On Z the sign is BS's ARROW convention: **negative moves the part that
        travels on Z up** ("up" in the UI) — the bed on CoreXY, which closes the
        nozzle-bed gap, and the toolhead on an i3 bed-slinger, which opens it.
        For a model-independent gap use ``move_nozzle_bed_gap``. On E, negative
        retracts.

        ⚠️ **Y and Z are inverted on non-CoreXY machines, X and E are not.**
        On a bed-slinger the Z axis carries the toolhead rather than the bed, so
        the same command means the opposite motion — the crash in upstream
        #1334. BS applies the flip to Y as well, which only becomes visible once
        Y is controllable at all.

        ⚠️ **The MQTT path cannot carry a distance.** ``xyz_ctrl`` has room for a
        direction and a coarse/fine ``mode`` (BS: ``mode = abs(value) >= 10``),
        and nothing else — so on a machine that speaks it, 3 mm and 9 mm are the
        same request, as are 10 mm and 200 mm. That is BS's protocol, not a
        simplification made here, and it is why callers must not promise a
        precise distance without checking which path this returns on.
        """
        axis = axis.upper()
        if axis not in ("X", "Y", "Z", "E"):
            logger.warning("[%s] Refusing to move unknown axis %r", self.serial_number, axis)
            return False
        if not distance:
            return False

        from backend.app.utils.printer_configs import is_bed_slinger

        # BS: ``if (!IsArchCoreXY()) { if (axis == "Y" || axis == "Z") value = -value; }``
        if is_bed_slinger(self.model) and axis in ("Y", "Z"):
            distance = -distance

        if self.state.print_option_support.get("mqtt_axis_ctrl"):
            if not self._client or not self.state.connected:
                logger.warning("[%s] Cannot move axis: not connected", self.serial_number)
                return False
            self._sequence_id += 1
            command = {
                "print": {
                    "command": "xyz_ctrl",
                    "axis": axis,
                    "dir": 1 if distance > 0 else -1,
                    "mode": 1 if abs(distance) >= 10 else 0,
                    "sequence_id": str(self._sequence_id),
                }
            }
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
            return True

        if axis == "E":
            # ⚠️ No endstop or ref-mode wrapper here, and that is BS's shape, not
            # an omission: the extruder has no soft endstops to push, and no
            # reference frame a jog could disturb.
            speed = AXIS_SPEED_E if speed is None else speed
            return self.send_gcode(f"M83\nG0 E{distance:.1f} F{speed}")

        speed = (AXIS_SPEED_XY if axis in ("X", "Y") else AXIS_SPEED_Z) if speed is None else speed
        return self.send_gcode(
            "\n".join(
                [
                    "M211 S",
                    "M211 X1 Y1 Z1",
                    "M1002 push_ref_mode",
                    "G91",
                    f"G1 {axis}{distance:.1f} F{speed}",
                    "M1002 pop_ref_mode",
                    "M211 R",
                ]
            )
        )

    def move_nozzle_bed_gap(self, gap: float) -> bool:
        """Open (positive) or close (negative) the nozzle-bed gap, on any model.

        ``G1 Z+`` opens the gap on every Bambu printer: the bed drops away from
        a fixed nozzle on CoreXY, the toolhead rises off a fixed bed on an i3
        bed-slinger. ``move_axis`` takes BS's arrow value instead and flips Z on
        i3 (``DevAxis::Ctrl_Axis``), so the gap is handed to it pre-flipped —
        the one flip still lives there, and both transports (g-code and
        ``xyz_ctrl``) carry the gap's direction.
        """
        from backend.app.utils.printer_configs import is_bed_slinger

        return self.move_axis("Z", -gap if is_bed_slinger(self.model) else gap)

    def extruder_control(self, length: float, extruder_index: int = 0) -> bool:
        """Push or pull filament by hand — BS ``command_extruder_control``.

        ``length`` is signed millimetres; negative retracts, which is what BS's
        "up" arrow sends.

        ⚠️ Machines on the new protocol get ``set_extrusion_length``, which names
        the extruder. The g-code fallback cannot: ``G0 E`` acts on whichever
        extruder is active, so on a dual-nozzle H2D it is unable to address the
        second one at all — the same gap the nozzle temperature had.

        ⚠️ **The caller owns the temperature check.** BS refuses below 170 °C
        (``TEMP_THRESHOLD_ALLOW_E_CTRL``) and it is not decoration: cold
        extrusion grinds a flat onto the filament and packs the gear teeth.
        """
        if self.state.enable_np:
            if not self._client or not self.state.connected:
                logger.warning("[%s] Cannot control extruder: not connected", self.serial_number)
                return False
            self._sequence_id += 1
            command = {
                "print": {
                    "command": "set_extrusion_length",
                    "extruder_index": int(extruder_index),
                    # BS casts to int — the protocol carries whole millimetres.
                    "length": int(length),
                    "sequence_id": str(self._sequence_id),
                }
            }
            self._client.publish(self.topic_publish, json.dumps(command), qos=1)
            return True

        return self.move_axis("E", length)

    def _camera_command(self, command: str, **fields) -> bool:
        """Publish on the ``camera`` envelope — a third namespace beside ``print``
        and ``system``, which is why it does not go through the usual helper."""
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send %s: not connected", self.serial_number, command)
            return False
        self._sequence_id += 1
        payload = {"camera": {"command": command, "sequence_id": str(self._sequence_id), **fields}}
        self._client.publish(self.topic_publish, json.dumps(payload), qos=1)
        return True

    def check_timelapse_storage(self, storage: str, total_layer: int) -> bool:
        """Ask whether there is room for a timelapse of this many layers.

        BS ``command_ipcam_check_timelapse_storage``. ⚠️ The answer arrives in
        the push as ``device.cam.tl_*_free_kb`` rather than as a reply to this
        message, so a caller wanting a fresh number asks and then reads state —
        the command is a nudge, not a query with a return value.
        """
        return self._camera_command(
            "ipcam_get_media_info",
            sub_command="is_timelapse_storage_enough",
            storage=storage,
            total_layer=int(total_layer),
        )

    def delete_oldest_timelapse(self, storage: str, total_layer: int) -> bool:
        """Free space by dropping the oldest recording — BS
        ``command_ipcam_delete_oldest_timelapse``, the "Confirm & Print" branch
        of its low-storage dialog."""
        return self._camera_command(
            "ipcam_delete_oldest_timelapse",
            storage=storage,
            total_layer=int(total_layer),
        )

    def disable_steppers(self) -> bool:
        """Release the motors so the toolhead can be pushed by hand (``M84``).

        BS has no MQTT command for this and publishes the g-code, so there is
        only one path.
        """
        return self.send_gcode("M84")

    def busy_on_other_job(self) -> bool:
        """BS ``DevicePageDeviceStateResolver::IsBusy``: printing, calibrating, an extrusion calibration or upgrading."""
        if self.state.state in _ACTIVE_PRINT_STATES:
            return True
        if self.state.extrusion_cali_status == "running":
            return True
        return self.state.firmware_upgrade_status in UPGRADING_STATUSES

    def _tray_mid_temp(self, tray: int | None) -> int:
        """The middle of a tray's ``nozzle_temp_min`` / ``nozzle_temp_max``, -1 when unknown (BS ``nozzle_temp_of``)."""
        if tray is None:
            return -1
        telemetry = getattr(self.state, "feed_telemetry", None)
        if telemetry is None:
            return -1
        layout = self.tray_layout()
        entry: object = None
        if layout.is_external(tray):
            entry = telemetry.external.get(tray)
        else:
            unit, slot = layout.slot_key(tray)
            for candidate in (telemetry.units.get(unit) or {}).get("tray", []) or []:
                if as_int(candidate.get("id")) == slot:
                    entry = candidate
                    break
        if not isinstance(entry, dict):
            return -1
        low, high = as_int(entry.get("nozzle_temp_min")), as_int(entry.get("nozzle_temp_max"))
        if not low or not high:
            return -1
        return (low + high) // 2

    def direct_rack_source_now(self) -> int | None:
        """The tray a direct rack's toolhead holds now, or None — 255 only when its ``snow`` named the input."""
        tray = self.state.tray_now
        if not isinstance(tray, int):
            return None
        return tray if self.tray_layout().is_journal_tray(tray) else None

    def _rack_change_filament(self, tray: int, *, load: bool, temper_check: bool = True) -> bool:
        """Publish a direct rack's ``ams_change_filament`` as Bambu Studio builds it (``direct_rack.change_filament_fields``).

        ``extruder_id`` 0; ``tar_temp`` the middle of the tray's range, ``curr_temp``
        that of the tray on the toolhead (-1 unknown). A load confirmed past the
        chamber check (BS62 ``check_chamber_soft_temp``) carries ``temper_check: false``.
        """
        from backend.app.utils.direct_rack import change_filament_fields

        layout = self.tray_layout()
        fields = change_filament_fields(tray, layout, load=load)
        if fields is None or not _rack_reaches(layout, tray):
            logger.info(
                "[%s] %s of tray %s not sent: no such slot", self.serial_number, "load" if load else "unload", tray
            )
            return False
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot change filament: not connected", self.serial_number)
            return False
        self._sequence_id += 1
        command = {
            "print": {
                "command": "ams_change_filament",
                "sequence_id": str(self._sequence_id),
                "curr_temp": self._tray_mid_temp(self.direct_rack_source_now()),
                "tar_temp": self._tray_mid_temp(tray),
                **fields,
                "extruder_id": 0,
            }
        }
        if load and not temper_check:
            command["print"]["temper_check"] = False
        command_json = json.dumps(command)
        logger.info("[%s] Publishing ams_change_filament (direct rack): %s", self.serial_number, command_json)
        self._client.publish(self.topic_publish, command_json, qos=1)
        return True

    def rack_unload_trays(self, trays: list[int]) -> bool:
        """Unload several hotends of a direct rack at once, as Bambu Studio's Unload (upstream #3531, #3737).

        One ``multi_slot_ams_change_filament`` naming every tray
        (``direct_rack.multi_unload_request``); with one tray Studio sends the
        single ``ams_change_filament``, and so does this. No ``temper_check``:
        Studio sends it only as false, and only for a load. The printer unloads
        the hotends one after another and asks for the hand pull at the end.
        """
        from backend.app.utils.direct_rack import multi_unload_request

        if len(trays) == 1:
            return self._rack_change_filament(trays[0], load=False)
        layout = self.tray_layout()
        request = multi_unload_request(trays, layout)
        if not request or not all(_rack_reaches(layout, tray) for tray in trays):
            logger.info("[%s] Unload of trays %s not sent: no such slot", self.serial_number, trays)
            return False
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot unload filament: not connected", self.serial_number)
            return False
        self._sequence_id += 1
        command = {
            "print": {
                "command": "multi_slot_ams_change_filament",
                "sequence_id": str(self._sequence_id),
                "is_load": False,
                "request_array": request,
            }
        }
        command_json = json.dumps(command)
        logger.info("[%s] Publishing multi_slot_ams_change_filament (unload): %s", self.serial_number, command_json)
        self._client.publish(self.topic_publish, command_json, qos=1)
        return True

    def ams_load_filament(self, tray_id: int, extruder_id: int | None = None, *, temper_check: bool = True) -> bool:
        """Load filament from a specific AMS tray.

        Args:
            tray_id: Global tray ID — 0..15 for AMS slots, 24..27 for the A2L
                AMS-Lite, 128..135 for an AMS-HT (its unit id), 254 for external
                spool (single-external printers and Ext-L on dual-nozzle H2D),
                255 for Ext-R on dual-nozzle H2D.
            extruder_id: Which hotend to feed (0 = right/main, 1 = left/deputy).
                Sent only when given, as BambuStudio does
                (``DeviceManager::command_ams_change_filament`` — an optional
                field it fills only with a Filament Track Switch fitted). Without
                a switch the firmware derives the hotend from the AMS's own
                wiring; with one every AMS sits on a switch inlet and a command
                naming no hotend is dropped (upstream 9500c046).

            temper_check: False only on a direct rack, after the operator confirmed a
                load into a warm chamber (BS62 ``check_chamber_soft_temp``).

        A direct rack (H3C, P3C) takes Bambu Studio's own shape, the tray deciding
        the PrintTool (``_rack_change_filament``); ``extruder_id`` is not asked there.

        Returns:
            True if command was sent, False otherwise
        """
        if self.direct_rack:
            return self._rack_change_filament(tray_id, load=True, temper_check=temper_check)
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot load filament: not connected", self.serial_number)
            return False

        # Build the ams_change_filament command. Encoding differs by target type:
        #   - AMS slots (0..15, A2L 24..27, AMS-HT 128..135): see
        #     change_filament_wire_ids; curr/tar_temp = -1.
        #   - External spool (tray_id=254): legacy capture from a single-extruder
        #     printer used slot_id=254, curr/tar_temp=-1; preserved here.
        #   - Ext-R on dual-nozzle H2D (tray_id=255): captured shape from
        #     BambuStudio uses slot_id=0 (extruder index, 0=right), and
        #     curr_temp/tar_temp = the actual right-nozzle temp. See upstream
        #     #891 for the BambuStudio traffic capture rationale.
        self._sequence_id += 1
        wire_target = tray_id
        if tray_id == 255:
            ams_id = 255
            slot_id = 0  # extruder index for the right nozzle
            right_temp = int(self.state.temperatures.get("nozzle_2", 0) or 0)
            if right_temp < 180:
                right_temp = 215  # Reasonable default if right nozzle is cold/unknown
            curr_temp = right_temp
            tar_temp = right_temp
        elif tray_id == 254:
            ams_id = 255  # External spool
            slot_id = 254
            curr_temp = -1
            tar_temp = -1
        else:
            # A regular AMS, the A2L AMS-Lite (physical unit 16) or an AMS-HT
            # (128-135), each as BambuStudio addresses it.
            ams_id, slot_id, wire_target = change_filament_wire_ids(tray_id)
            curr_temp = -1
            tar_temp = -1

        command = {
            "print": {
                "command": "ams_change_filament",
                "sequence_id": str(self._sequence_id),
                "ams_id": ams_id,
                "slot_id": slot_id,
                "target": wire_target,
                "curr_temp": curr_temp,
                "tar_temp": tar_temp,
            }
        }
        if extruder_id is not None:
            command["print"]["extruder_id"] = int(extruder_id)

        command_json = json.dumps(command)
        logger.info("[%s] Publishing ams_change_filament command: %s", self.serial_number, command_json)
        self._client.publish(self.topic_publish, command_json, qos=1)
        logger.info("[%s] Loading filament from tray %s (AMS %s slot %s)", self.serial_number, tray_id, ams_id, slot_id)

        # Track this load request for H2D dual-nozzle disambiguation
        # H2D reports only slot number (0-3) in tray_now, so we use our tracked value.
        # An AMS-HT too: its tray is matched as slot 0 (see the tray_now block),
        # and remembering it replaces a target an earlier, unconfirmed load left.
        self.state.pending_tray_target = tray_id
        logger.info("[%s] Set pending_tray_target=%s for H2D disambiguation", self.serial_number, tray_id)

        return True

    def ams_unload_filament(self, tray_id: int | None = None) -> bool:
        """Unload filament — from the slot named, or whatever ``tray_now`` names.

        Args:
            tray_id: Global tray id of the slot to unload. The command is then
                addressed to that slot's AMS and, on a dual-nozzle printer, sent
                only if some hotend is fed from it — BambuStudio's
                ``StatusPanel::on_ams_unload`` walks the extruders and publishes
                nothing when none matches. ``tray_now`` is one value for the
                whole printer, so with both hotends loaded it names only one of
                them (upstream 9500c046). Omitted: the printer-wide unload.

        A direct rack (H3C, P3C) unloads the tray named — without one, the tray
        the toolhead holds (upstream's door; Studio has none) — in Bambu Studio's
        shape, ``slot_id 255 - k`` (``_rack_change_filament``).

        Returns:
            True if command was sent, False when not connected or when no
            hotend holds the named slot.
        """
        if self.direct_rack:
            source = tray_id if tray_id is not None else self.direct_rack_source_now()
            if source is None:
                logger.info("[%s] Unload skipped: the toolhead holds nothing", self.serial_number)
                return False
            return self._rack_change_filament(source, load=False)
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot unload filament: not connected", self.serial_number)
            return False

        # Get the currently loaded tray info
        tray_now = self.state.tray_now
        source_tray = tray_now if tray_id is None else tray_id
        logger.info("[%s] Unload requested, tray_now=%s, tray_id=%s", self.serial_number, tray_now, tray_id)

        # Determine source ams_id for the unload command
        if source_tray == 255 or source_tray == 254:
            ams_id = 255  # No filament or external spool
        else:
            # Source AMS: the A2L AMS-Lite as physical 16, an AMS-HT as its unit id.
            ams_id = change_filament_wire_ids(source_tray)[0]

        # The holder check exists only to tell two hotends apart. On one hotend
        # tray_now already names the loaded slot, and a single-nozzle ``snow``
        # has never been read off the wire — staking every X1C/P1S/A1 unload on
        # its encoding would buy nothing. Gated on the runtime flag (set from a
        # 2-entry extruder block), not the model table, whose name fallback calls
        # at least one single-nozzle machine dual (#1386). 254/255 are not
        # ams*4+slot, so the local-slot arithmetic cannot describe them.
        if tray_id is not None and tray_id not in (254, 255) and self._is_dual_nozzle and self.state.extruder_slots:
            local_slot = change_filament_wire_ids(tray_id)[1]
            holder = next(
                (ext for ext, slot in self.state.extruder_slots.items() if slot.holds(ams_id, local_slot)),
                None,
            )
            if holder is None:
                logger.info(
                    "[%s] Unload skipped: no hotend is fed from AMS %s slot %s", self.serial_number, ams_id, local_slot
                )
                return False
            logger.info("[%s] Unloading AMS %s slot %s from hotend %s", self.serial_number, ams_id, local_slot, holder)

        # Command format from BambuStudio traffic capture:
        # - No extruder_id field
        # - For UNLOAD: curr_temp and tar_temp are the actual nozzle temp (e.g., 210)
        # - slot_id=255 and target=255 for unload
        # Get current nozzle temperature for the unload command
        nozzle_temp = int(self.state.temperatures.get("nozzle", 210))
        if nozzle_temp < 180:
            nozzle_temp = 210  # Default to PLA temp if nozzle is cold

        self._sequence_id += 1
        command = {
            "print": {
                "command": "ams_change_filament",
                "sequence_id": str(self._sequence_id),
                "ams_id": ams_id,
                "slot_id": 255,  # 255 = unload marker
                "target": 255,  # 255 = unload destination
                "curr_temp": nozzle_temp,
                "tar_temp": nozzle_temp,
            }
        }

        command_json = json.dumps(command)
        logger.info("[%s] Publishing ams_change_filament (unload) command: %s", self.serial_number, command_json)
        self._client.publish(self.topic_publish, command_json, qos=1)
        logger.info("[%s] Unloading filament (tray_now was %s)", self.serial_number, tray_now)

        # Clear tracked load request since we're unloading
        self.state.pending_tray_target = None
        logger.info("[%s] Cleared pending_tray_target (unload)", self.serial_number)

        return True

    def ams_control(self, action: str) -> bool:
        """Control AMS operations.

        Args:
            action: "resume", "reset", "pause" or "abort" — Bambu Studio's Retry
                and Stop of a filament change are ``resume`` and ``abort``
                (``AFH/PageFilament.cpp:457-474``).

        Returns:
            True if command was sent, False otherwise
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot control AMS: not connected", self.serial_number)
            return False

        if action not in ("resume", "reset", "pause", "abort"):
            logger.warning("[%s] Invalid AMS action: %s", self.serial_number, action)
            return False

        command = {"print": {"command": "ams_control", "param": action, "sequence_id": "0"}}
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] AMS control: %s", self.serial_number, action)
        return True

    def _rfid_refresh_refusal(self) -> str | None:
        """Why an RFID re-read cannot start now, or ``None``.

        The AMS has to move the filament to read a tag, which it cannot do with
        one loaded — BambuStudio refuses up front for the same reason
        (``StatusPanel``: "the filament is loaded to the toolhead").
        """
        tray_now = self.state.tray_now
        if tray_now == 255:
            return None
        if tray_now == 254:
            loaded_tray = "external spool"
        elif tray_now >= 0 and tray_now < 128:
            unit, slot = regular_slot_key(tray_now)
            loaded_tray = f"AMS {unit + 1} slot {slot + 1}"
        else:
            loaded_tray = f"tray {tray_now}"
        logger.warning("[%s] Cannot refresh AMS tray: filament loaded from %s", self.serial_number, loaded_tray)
        return f"Please unload filament first. Currently loaded: {loaded_tray}"

    def _rfid_gcode_allowed(self, ams_id: int, tray_id: int) -> bool:
        """Whether the legacy ``M620 R`` may be sent for this slot right now.

        A ``gcode_line`` runs inside whatever the printer is doing, so never
        with a job loaded; and the gcode's tray index is ``ams * 4 + slot``,
        which names only the regular units 0-3 — never an AMS-HT, the A2L
        AMS-Lite or the external holder.
        """
        return self.state.state not in _ACTIVE_PRINT_STATES and 0 <= ams_id <= 3 and 0 <= tray_id <= 3

    def _rfid_first_command(self, ams_id: int, tray_id: int) -> str:
        """``"rfid"`` (``ams_get_rfid``) or ``"gcode"`` (``M620 R``), chosen as BambuStudio chooses.

        BambuStudio decides by capability BEFORE sending, never by a refusal
        (``StatusPanel.cpp`` / ``AmsControlWeb/ViewModelActions.cpp``):
        ``is_enable_np || is_enable_ams_np`` → ``command_ams_refresh_rfid2``
        (``ams_get_rfid``), otherwise ``command_ams_refresh_rfid`` (the gcode).

        Both flags latch from status frames, so right after a connect "not
        latched" may only mean "not reported yet". Until the printer has
        reported its state the answer is ``ams_get_rfid`` — the command we
        always sent — and the gcode stays a fallback.
        """
        new_protocol = self.state.enable_np or self.state.enable_ams_np
        reported = self.state.state not in (None, "", "unknown")
        if not new_protocol and reported and self._rfid_gcode_allowed(ams_id, tray_id):
            return "gcode"
        return "rfid"

    def _publish_rfid_get(self, ams_id: int, tray_id: int) -> str:
        """Publish ``ams_get_rfid`` as BambuStudio builds it; return its sequence id.

        A direct rack's slot is addressed as Studio's ``command_ams_refresh_rfid2``
        does (``direct_rack.rfid_read_target``): a rack AMS slot as is, an input of
        a TPU285 hotend through that hotend's rack slot with ``mode 1``.
        """
        from backend.app.utils.direct_rack import rfid_read_target

        # A2L AMS-Lite: physical unit 16 + local slot (matches ams_mapping2).
        wire_ams_id, wire_slot_id, mode = ams_id, tray_id, 0
        if (_a2l := a2l_lite_wire_ids(ams_id, tray_id)) is not None:
            wire_ams_id, wire_slot_id, _ = _a2l
        elif (rack_target := rfid_read_target(self.rack_state(), self.tray_layout(), ams_id, tray_id)) is not None:
            wire_ams_id, wire_slot_id, mode = rack_target
        self._sequence_id += 1
        seq = str(self._sequence_id)
        # Registered before the publish, so a fast answer cannot arrive first.
        self._pending_rfid_acks[seq] = None
        command = {
            "print": {
                "command": "ams_get_rfid",
                "sequence_id": seq,
                "ams_id": wire_ams_id,
                "slot_id": wire_slot_id,
                # BambuStudio always sends it (``command_ams_refresh_rfid2``): 0 = this slot's own
                # tag, 1 = the TPU tag of a direct rack's input, read through its rack slot.
                "mode": mode,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] RFID re-read: ams_get_rfid AMS %s slot %s seq=%s", self.serial_number, ams_id, tray_id, seq)
        return seq

    def _publish_rfid_gcode(self, ams_id: int, tray_id: int) -> str | None:
        """Publish the legacy re-read gcode exactly as BambuStudio writes it; its sequence id, None if not sent."""
        tray_index = legacy_tray_index(ams_id, tray_id)
        event, result = threading.Event(), {"success": False, "reason": ""}
        # ``command_ams_refresh_rfid``: "M620 R%1% \n" — the space and the newline are BambuStudio's.
        seq = self.send_gcode_awaiting_ack(f"M620 R{tray_index} \n", event, result)
        if seq is None:
            return None
        self._rfid_gcode_acks[seq] = (event, result)
        logger.info(
            "[%s] RFID re-read: M620 R%s (AMS %s slot %s) seq=%s", self.serial_number, tray_index, ams_id, tray_id, seq
        )
        return seq

    def _route_rfid_ack(self, print_data: dict) -> None:
        """Deliver an ``ams_get_rfid`` verdict to its waiter and say it in the log.

        Runs on the MQTT thread; ``await_rfid_refresh`` only reads the slot.
        """
        _log_command_verdict(self.serial_number, print_data)
        ack_seq = str(print_data.get("sequence_id", ""))
        # Only a slot somebody is waiting on — the topic is shared with the
        # printer's screen and the Bambu app.
        if ack_seq in self._pending_rfid_acks:
            self._pending_rfid_acks[ack_seq] = print_data

    async def _await_rfid_verdict(self, command: str, seq: str, timeout: float) -> tuple[bool, str]:
        """``(accepted, reason)`` for one published re-read command.

        Silence is acceptance: no answer is not evidence of a refusal, and some
        firmware sends none. Only an explicit non-success verdict is a refusal.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        try:
            while loop.time() < deadline:
                if command == "rfid":
                    ack = self._pending_rfid_acks.get(seq)
                    if ack is not None:
                        result = str(ack.get("result", "")).lower()
                        if result in ("success", "ok", ""):
                            return True, ""
                        return False, str(ack.get("reason", "") or "").strip() or result
                else:
                    event, outcome = self._rfid_gcode_acks[seq]
                    if event.is_set():
                        logger.info(
                            "[%s] M620 R response: success=%s reason=%s seq=%s",
                            self.serial_number,
                            outcome["success"],
                            outcome["reason"],
                            seq,
                        )
                        if outcome["success"]:
                            return True, ""
                        return False, str(outcome["reason"] or "").strip() or "fail"
                await asyncio.sleep(0.05)
            logger.info("[%s] RFID re-read: no answer to seq=%s within %ss", self.serial_number, seq, timeout)
            return True, ""
        finally:
            self._pending_rfid_acks.pop(seq, None)
            if self._rfid_gcode_acks.pop(seq, None) is not None:
                self._ack_listeners.pop(seq, None)

    def ams_refresh_tray(self, ams_id: int, tray_id: int) -> tuple[bool, str]:
        """Trigger RFID re-read for a specific AMS tray.

        Sends the command BambuStudio would send to this printer (see
        ``_rfid_first_command``) and returns once it is published. The
        printer's answer is read by :meth:`await_rfid_refresh`.

        Args:
            ams_id: AMS unit ID (0-3, or 128 for H2D external tray)
            tray_id: Tray ID within the AMS (0-3)

        Returns:
            Tuple of (success, message)
        """
        if self._refuse_slot_outside_rack("RFID refresh", ams_id, tray_id):
            return False, "This printer has no such slot"
        self._rfid_attempts.pop((ams_id, tray_id), None)
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot refresh AMS tray: not connected", self.serial_number)
            return False, "Printer not connected"

        # Check if filament is currently loaded (tray_now != 255)
        # RFID refresh requires the AMS to move filament, which can't happen if one is loaded.
        # Not on a direct rack: each hotend holds its own filament, and Studio reads a rack
        # slot without that rule (``direct_rack.slot_actions`` decides there).
        refusal = None if self.direct_rack else self._rfid_refresh_refusal()
        if refusal is not None:
            return False, refusal

        command = "rfid" if self.direct_rack else self._rfid_first_command(ams_id, tray_id)
        seq = (
            self._publish_rfid_gcode(ams_id, tray_id) if command == "gcode" else self._publish_rfid_get(ams_id, tray_id)
        )
        if seq is None:
            return False, "Printer not connected"
        self._rfid_attempts[(ams_id, tray_id)] = (command, seq)

        return True, f"Refreshing AMS {ams_id} tray {tray_id}"

    def ams_read_all_rfid(self, ams_id: int) -> bool:
        """P3C "Read all": ``ams_get_slots_rfid {ams_id, mode 1}`` for an AMS 3P (BS62 ``AFH/PageFilament.cpp:349-362``)."""
        from backend.app.utils.tray_ids import AmsType

        if self.tray_layout().ams_type(ams_id) != AmsType.ZMULTI_B:
            logger.info("[%s] Read all not sent: AMS %s is not an AMS 3P", self.serial_number, ams_id)
            return False
        if not self._client or not self.state.connected:
            return False
        self._sequence_id += 1
        command = {
            "print": {
                "command": "ams_get_slots_rfid",
                "sequence_id": str(self._sequence_id),
                "ams_id": ams_id,
                "mode": 1,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] RFID read all: AMS %s", self.serial_number, ams_id)
        return True

    async def await_rfid_refresh(self, ams_id: int, tray_id: int, timeout: float = 3.0) -> tuple[bool, str]:
        """The printer's verdict on the re-read :meth:`ams_refresh_tray` just sent.

        On an explicit refusal the other command is tried once, and its verdict
        is read too (upstream 1cc4bae5d, owner's Р10):

        * ``ams_get_rfid`` refused → the legacy ``M620 R``, only on a model
          BambuStudio's older protocol covers, only with no job loaded, only for
          the regular units 0-3;
        * ``M620 R`` refused → ``ams_get_rfid``, the command every printer was
          sent before.

        Returns ``(accepted, reason)``; ``reason`` is the printer's own word.
        """
        attempt = self._rfid_attempts.pop((ams_id, tray_id), None)
        if attempt is None:
            return True, ""
        command, seq = attempt
        accepted, reason = await self._await_rfid_verdict(command, seq, timeout)
        if accepted:
            return True, ""

        from backend.app.utils.printer_models import uses_legacy_rfid_refresh

        if command == "rfid":
            if not (uses_legacy_rfid_refresh(self.model) and self._rfid_gcode_allowed(ams_id, tray_id)):
                return False, reason
            fallback = "gcode"
        else:
            fallback = "rfid"
        if not self._client or not self.state.connected or self._rfid_refresh_refusal() is not None:
            return False, reason
        logger.info(
            "[%s] RFID re-read refused (%s: %s); trying %s",
            self.serial_number,
            command,
            reason or "no reason",
            fallback,
        )
        seq = (
            self._publish_rfid_gcode(ams_id, tray_id)
            if fallback == "gcode"
            else self._publish_rfid_get(ams_id, tray_id)
        )
        if seq is None:
            return False, reason
        accepted, fallback_reason = await self._await_rfid_verdict(fallback, seq, timeout)
        if accepted:
            return True, ""
        return False, fallback_reason or reason

    def ams_set_filament_setting(
        self,
        ams_id: int,
        tray_id: int,
        tray_info_idx: str,
        tray_type: str,
        tray_sub_brands: str,
        tray_color: str,
        nozzle_temp_min: int,
        nozzle_temp_max: int,
        setting_id: str = "",
        cols: list[str] | None = None,
        ctype: int = 0,
        weight_follows: bool = False,
    ) -> bool:
        """Set AMS tray filament settings (type, color, temperature).

        Note: K value is set separately via extrusion_cali_sel command.

        Args:
            ams_id: AMS unit ID (0-3 for regular AMS, 128-135 for HT AMS)
            tray_id: Tray ID within the AMS (0-3)
            tray_info_idx: Filament ID short format (e.g., "GFL05")
            tray_type: Filament type (e.g., "PLA", "PETG")
            tray_sub_brands: ACCEPTED BUT NO LONGER SENT — BS does not include
                it in ams_filament_setting; slot display names come from the
                identity resolver now. The kwarg survives one release for the
                callers still passing it.
            tray_color: Color in RRGGBBAA hex format (e.g., "FFFF00FF")
            nozzle_temp_min: Minimum nozzle temperature
            nozzle_temp_max: Maximum nozzle temperature
            setting_id: Full setting ID with version (e.g., "GFSL05_07") - optional
            cols: The colours of a spool of several (RRGGBBAA each); empty for
                one colour (``utils/ams_slot_colors.spool_stops``).
            ctype: Their kind: 0 gradient, 1 multi-colour.
            weight_follows: The slot's weight follows this setting (G03 §W4): on a model that takes
                it, the command gets a sequence id of its own and the slot weight's sender is called
                (``on_setting_accepted``) on an explicit ``success`` within 10 s — at once when the slot
                already held this preset, as Bambu Studio (``AMSMaterialsSetting``).

        ``cols`` / ``ctype`` go only to a printer with manual multi-colour
        editing (``fun2`` bit 23), and always there: one colour as
        ``[tray_color]`` with ``ctype`` 2 — Bambu Studio's
        ``AMSMaterialsSetting`` parity (upstream #3767).

        Returns:
            True if command was sent, False otherwise
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set AMS filament setting: not connected", self.serial_number)
            return False
        if self._refuse_slot_outside_rack("ams_filament_setting", ams_id, tray_id):
            return False

        # A direct-connected rack (H3C, P3C): a rack AMS slot or a PrintTool's
        # input in Bambu Studio's form (``direct_rack.filament_setting_ids``) —
        # the branches below would send a rack slot as an AMS-HT's (slot 0).
        rack_ids = filament_setting_ids(ams_id, tray_id, self.tray_layout())
        # Calculate mqtt IDs based on AMS type.
        # External-spool convention verified against a BambuStudio → X1C
        # packet capture (upstream Bambuddy #1279, May 2026): for
        # ``ams_filament_setting`` Studio sends the *global* tray index
        # in ``tray_id``, not a local position within the virtual unit.
        # The printer's response echoes ``tray_id: 0`` (slot position),
        # which is what the original code was matching — but the
        # request and response use different semantics for that field.
        # Sending ``tray_id: 0`` is what the P1S in #1279 rejected with
        # ``result: "fail"``, silently breaking external-spool filament
        # selection on every Bambu printer with no AMS or external
        # spool in active use.
        if rack_ids is not None:
            mqtt_ams_id, mqtt_tray_id, slot_id = rack_ids
        elif ams_id == 255:
            vt_tray = self.state.raw_data.get("vt_tray", []) if self.state.raw_data else []
            if len(vt_tray) > 1:
                # Dual external slots (H2D): each ext slot is its own
                # virtual AMS unit (254=ext-L / slot 0, 255=ext-R /
                # slot 1). The dual case is NOT covered by the X1C
                # capture — left at ``mqtt_tray_id = 0`` until a
                # captured Studio → H2D exchange confirms the correct
                # value.
                mqtt_ams_id = external_tray_id(tray_id)
                mqtt_tray_id = 0
            else:
                # Single external slot (X1C, P1S, A1): global tray_id=254.
                mqtt_ams_id = 255
                mqtt_tray_id = 254
            slot_id = 0
        elif (_a2l := a2l_lite_wire_ids(ams_id, tray_id)) is not None:
            # A2L AMS-Lite: physical unit 16, local 0-3 slot (matches the
            # firmware's own ams_mapping2 {ams_id:16, slot_id:0-3}).
            mqtt_ams_id, slot_id, _ = _a2l
            mqtt_tray_id = slot_id
        elif ams_id <= 3:
            mqtt_ams_id = ams_id
            mqtt_tray_id = tray_id
            slot_id = tray_id
        else:
            # AMS-HT: single tray per unit
            mqtt_ams_id = ams_id
            mqtt_tray_id = tray_id
            slot_id = 0

        sequence_id = "0"
        held_preset = False
        if weight_follows and ams_id != 255 and model_takes_weight(self.model):
            held_preset = self._slot_holds_preset(ams_id, tray_id, tray_info_idx)
            if not held_preset:
                # Studio sends the weight only once the printer has accepted the setting
                # (CtrlSetFilamentWeightAfter); the answer is matched by its own sequence id.
                self._sequence_id += 1
                sequence_id = str(self._sequence_id)
                now = time.monotonic()
                self._expire_unanswered_settings(now)
                self._settings_awaiting_answer[sequence_id] = (
                    ams_id,
                    tray_id,
                    now + self._weight_after_setting_timeout,
                )

        command = {
            "print": {
                "command": "ams_filament_setting",
                "ams_id": mqtt_ams_id,
                "tray_id": mqtt_tray_id,
                "slot_id": slot_id,
                "tray_info_idx": tray_info_idx,
                "tray_type": tray_type,
                # UPPERCASE, always: lowercase hex is silently read as zeros by
                # P1S firmware and acknowledged as a success (upstream #2987).
                "tray_color": wire_tray_color(tray_color),
                "nozzle_temp_min": nozzle_temp_min,
                "nozzle_temp_max": nozzle_temp_max,
                "sequence_id": sequence_id,
            }
        }

        # Include setting_id if provided (helps slicer show correct profile)
        if setting_id:
            command["print"]["setting_id"] = setting_id

        # A printer with manual multi-colour editing takes a configured slot's
        # colour from cols / ctype and keeps its old one otherwise; Bambu Studio
        # sends them only there (fun2 bit 23), one colour as [tray_color] with
        # ctype 2. Every colour gets the same case as tray_color.
        if self.state.manual_multi_color:
            sent_cols = [wire_tray_color(c) for c in (cols or [tray_color])]
            command["print"]["cols"] = sent_cols
            command["print"]["ctype"] = ctype if len(sent_cols) > 1 else CTYPE_SINGLE

        command_json = json.dumps(command)
        logger.info(
            f"[{self.serial_number}] Publishing ams_filament_setting: AMS {ams_id}, tray {tray_id}, tray_info_idx={tray_info_idx}, setting_id={setting_id}"
        )
        logger.debug("[%s] ams_filament_setting command: %s", self.serial_number, command_json)
        self._last_ams_cmd_time = time.monotonic()  # zombie detection (#887)
        self._client.publish(self.topic_publish, command_json, qos=1)
        if held_preset and self.on_setting_accepted is not None:
            self.on_setting_accepted(ams_id, tray_id)
        return True

    # How long a slot weight waits for the printer to accept the setting before it: the same 10 s
    # after which an unanswered setting counts against the session (#887).
    _weight_after_setting_timeout: float = 10.0

    def _slot_holds_preset(self, ams_id: int, tray_id: int, tray_info_idx: str) -> bool:
        """Whether the live tray already holds the filament this setting names."""
        if not tray_info_idx:
            return False
        units = (self.state.raw_data or {}).get("ams") if self.state.raw_data else None
        if isinstance(units, dict):
            units = units.get("ams", [])
        for unit in units if isinstance(units, list) else []:
            if not isinstance(unit, dict) or str(unit.get("id")) != str(ams_id):
                continue
            for tray in unit.get("tray", []) or []:
                if isinstance(tray, dict) and str(tray.get("id")) == str(tray_id):
                    return str(tray.get("tray_info_idx") or "") == tray_info_idx
        return False

    def setting_awaits_answer(self, ams_id: int, tray_id: int) -> bool:
        """A setting the slot's weight follows was sent and its answer is still due."""
        now = time.monotonic()
        self._expire_unanswered_settings(now)
        return any(
            a == ams_id and t == tray_id and until > now
            for a, t, until in list(self._settings_awaiting_answer.values())
        )

    def _expire_unanswered_settings(self, now: float) -> None:
        """Drop the settings whose answer did not come in time, each with a log line, as Studio logs its
        TimedOut: the slot's weight is not sent for them, and its next trigger tries again."""
        for seq, (ams_id, tray_id, until) in list(self._settings_awaiting_answer.items()):
            if until <= now and self._settings_awaiting_answer.pop(seq, None) is not None:
                logger.info(
                    "[%s] Not sending the filament weight for AMS %s tray %s: ams_filament_setting got no answer "
                    "within %.0f s",
                    self.serial_number,
                    ams_id,
                    tray_id,
                    self._weight_after_setting_timeout,
                )

    def _weight_after_setting(self, answer: dict) -> None:
        """The answer to a setting a slot weight waits for: the weight's sender on an explicit success in time.

        A refusal, an answer without a result or a late one drops it, with a log line; the next trigger tries
        again (G03 §W4).
        """
        pending = self._settings_awaiting_answer.pop(str(answer.get("sequence_id", "")), None)
        if pending is None:
            return
        ams_id, tray_id, deadline = pending
        result = answer.get("result")
        late = time.monotonic() > deadline
        if late or not isinstance(result, str) or result.lower() != "success":
            logger.info(
                "[%s] Not sending the filament weight for AMS %s tray %s: ams_filament_setting answered result=%s%s",
                self.serial_number,
                ams_id,
                tray_id,
                result,
                " (late)" if late else "",
            )
            return
        if self.on_setting_accepted is not None:
            self.on_setting_accepted(ams_id, tray_id)

    def ams_set_filament_weight(self, ams_id: int, tray_id: int, weight: FilamentWeight) -> bool:
        """Set an AMS slot's total and remaining filament weight, in grams (G03 §W2).

        Bambu Studio's ``set_filament_weight`` (``DevFilaSystem::CtrlSetFilamentWeight``); the printer
        reports it back as the tray's ``remain`` percentage. Only ``services/slot_filament_weight`` calls
        it. A direct rack's slot goes in its rack form (``direct_rack.filament_setting_ids``).

        Returns:
            True if the command was sent; False when not connected, the slot is not the rack's, or the
            printer does not take this weight for this slot
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set filament weight: not connected", self.serial_number)
            return False
        if self._refuse_slot_outside_rack("set_filament_weight", ams_id, tray_id):
            return False
        if not slot_takes_weight(self.model, ams_id, weight):
            logger.debug(
                "[%s] Not setting filament weight %s on AMS %s tray %s: not taken here (model %s)",
                self.serial_number,
                weight,
                ams_id,
                tray_id,
                self.model,
            )
            return False
        rack_ids = filament_setting_ids(ams_id, tray_id, self.tray_layout())
        if rack_ids is not None:
            mqtt_ams_id, _mqtt_tray, slot_id = rack_ids
        elif ams_id <= 3:
            mqtt_ams_id, slot_id = ams_id, tray_id
        else:
            mqtt_ams_id, slot_id = ams_id, 0  # AMS-HT: a single tray per unit
        self._sequence_id += 1
        command = {
            "print": {
                "command": "set_filament_weight",
                "sequence_id": str(self._sequence_id),
                "ams_id": mqtt_ams_id,
                "slot_id": slot_id,
                "total": weight.total,
                "remain": weight.remain,
                "src_id": 1,
            }
        }
        logger.info(
            "[%s] Publishing set_filament_weight: AMS %s, tray %s, %d of %d g",
            self.serial_number,
            ams_id,
            tray_id,
            weight.remain,
            weight.total,
        )
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        return True

    def reset_ams_slot(self, ams_id: int, tray_id: int) -> bool:
        """Reset an AMS slot to empty/unconfigured state.

        Args:
            ams_id: AMS unit ID (0-3 for regular AMS, 128-135 for HT AMS)
            tray_id: Tray ID within the AMS (0-3)

        Returns:
            True if command was sent, False otherwise
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot reset AMS slot: not connected", self.serial_number)
            return False
        if self._refuse_slot_outside_rack("reset slot", ams_id, tray_id):
            return False

        # Calculate mqtt IDs based on AMS type — same convention as
        # ``ams_set_filament_setting`` above. See its comment for the
        # #1279 capture rationale. A direct rack: Studio's form, as there.
        rack_ids = filament_setting_ids(ams_id, tray_id, self.tray_layout())
        if rack_ids is not None:
            mqtt_ams_id, mqtt_tray_id, slot_id = rack_ids
        elif ams_id == 255:
            vt_tray = self.state.raw_data.get("vt_tray", []) if self.state.raw_data else []
            if len(vt_tray) > 1:
                # Dual external slots (H2D): each ext slot is its own
                # virtual AMS unit. Dual-external left at
                # ``mqtt_tray_id = 0`` pending a Studio → H2D capture.
                mqtt_ams_id = external_tray_id(tray_id)
                mqtt_tray_id = 0
            else:
                # Single external slot (X1C, P1S, A1): global tray_id=254.
                mqtt_ams_id = 255
                mqtt_tray_id = 254
            slot_id = 0
        elif (_a2l := a2l_lite_wire_ids(ams_id, tray_id)) is not None:
            # A2L AMS-Lite: physical unit 16, local 0-3 slot (matches the
            # firmware's own ams_mapping2 {ams_id:16, slot_id:0-3}).
            mqtt_ams_id, slot_id, _ = _a2l
            mqtt_tray_id = slot_id
        elif ams_id <= 3:
            mqtt_ams_id = ams_id
            mqtt_tray_id = tray_id
            slot_id = tray_id
        else:
            # AMS-HT: single tray per unit
            mqtt_ams_id = ams_id
            mqtt_tray_id = tray_id
            slot_id = 0

        command = {
            "print": {
                "command": "ams_filament_setting",
                "ams_id": mqtt_ams_id,
                "tray_id": mqtt_tray_id,
                "slot_id": slot_id,
                "tray_info_idx": "",
                "tray_type": "",
                "tray_sub_brands": "",
                "tray_color": "00000000",
                "nozzle_temp_min": 0,
                "nozzle_temp_max": 0,
                "sequence_id": "0",
            }
        }

        command_json = json.dumps(command)
        logger.info("[%s] Resetting AMS slot: AMS %s, tray %s", self.serial_number, ams_id, tray_id)
        logger.debug("[%s] reset_ams_slot command: %s", self.serial_number, command_json)
        self._last_ams_cmd_time = time.monotonic()  # zombie detection (#887)
        self._client.publish(self.topic_publish, command_json, qos=1)
        return True

    # ----------------- AMS Settings dialog publishers -----------------
    # The four below back the BambuStudio AMSSetting dialog (port). The
    # firmware_switch + reorder commands live in separate methods because
    # their payloads are not yet pinned down.

    def ams_user_setting(
        self,
        startup_read: bool,
        tray_read: bool,
        calibrate_remain: bool,
    ) -> tuple[bool, str | None]:
        """BS ``command_ams_user_settings`` (DeviceManager.cpp:1575).

        Sends the three RFID/remain toggles in one MQTT message.
        ``ams_id=-1`` is BS's "apply to every AMS on this printer" convention.
        Stamps a 3-second hold-timer on the three corresponding state fields
        so the push parser doesn't clobber the just-sent value while the
        printer confirms.

        Returns:
            (success, sequence_id_string_or_None)
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send ams_user_setting: not connected", self.serial_number)
            return False, None

        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "ams_user_setting",
                "sequence_id": seq,
                "ams_id": -1,
                "startup_read_option": bool(startup_read),
                "tray_read_option": bool(tray_read),
                "calibrate_remain_flag": bool(calibrate_remain),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        now = time.time()
        self.state.ams_settings_hold["ams_insertion_update"] = now
        self.state.ams_settings_hold["ams_power_on_update"] = now
        self.state.ams_settings_hold["ams_remain_capacity"] = now
        logger.info(
            "[%s] ams_user_setting: startup=%s tray=%s remain=%s seq=%s",
            self.serial_number,
            startup_read,
            tray_read,
            calibrate_remain,
            seq,
        )
        return True, seq

    def print_option_auto_switch_filament(self, enabled: bool) -> tuple[bool, str | None]:
        """BS ``command_ams_switch_filament`` (DeviceManager.cpp:1751).

        Routed through ``print.command = "print_option"`` (NOT
        ``ams_user_setting``) — same channel as ``air_print_detect``.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send print_option auto_switch_filament: not connected", self.serial_number)
            return False, None

        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "print_option",
                "sequence_id": seq,
                "auto_switch_filament": bool(enabled),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.ams_settings_hold["ams_auto_switch_filament"] = time.time()
        logger.info(
            "[%s] print_option auto_switch_filament=%s seq=%s",
            self.serial_number,
            enabled,
            seq,
        )
        return True, seq

    def print_option_air_print_detect(self, enabled: bool) -> tuple[bool, str | None]:
        """BS ``command_ams_air_print_detect`` (DeviceManager.cpp:1765)."""
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send print_option air_print_detect: not connected", self.serial_number)
            return False, None

        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "print_option",
                "sequence_id": seq,
                "air_print_detect": bool(enabled),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        self.state.ams_settings_hold["ams_air_print_detect"] = time.time()
        self.state.printer_settings_hold["air_print_nonvisual"] = time.time()
        logger.info(
            "[%s] print_option air_print_detect=%s seq=%s",
            self.serial_number,
            enabled,
            seq,
        )
        return True, seq

    def ams_calibrate(self, ams_id: int) -> bool:
        """BS ``command_ams_calibrate`` (DeviceManager.cpp:1595): ``M620 C<id>``.

        Wrapped via the existing ``send_gcode`` so the printer's
        ``gcode_claim_action`` envelope is added consistently with our other
        macro calls.
        """
        return self.send_gcode(f"M620 C{int(ams_id)}\n")

    def ams_firmware_switch(self, firmware_idx: int) -> tuple[bool, str | None]:
        """BS ``DevAmsSystemFirmwareSwitch::CrtlSwitchFirmware`` (DevFilaAmsSettingCtrl.cpp).

        Note: this payload sits under ``upgrade`` (NOT ``print``). ``src_id=1``
        is the slicer identifier — we reuse 1 so the printer treats us the
        same as BambuStudio.

        ``firmware_idx`` is the **id the device reported** for the chosen entry,
        never a position in a list. BS sends ``m_type_combobox->GetSelection()``
        — a row index — which coincides with the id only because the two A1
        personalities happen to be 0 and 1; the wire field is documented as the
        id, so we send the id and stay correct if a third ever appears.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send ams_firmware_switch: not connected", self.serial_number)
            return False, None

        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "upgrade": {
                "command": "mc_for_ams_firmware_upgrade",
                "sequence_id": seq,
                "src_id": 1,
                "id": int(firmware_idx),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        # BS latches ``m_status = "SWITCHING"`` locally the moment the publish
        # succeeds, so the picker disappears before the printer has said
        # anything (DevFilaAmsSettingCtrl.cpp). We do the same, and take the
        # standard 3 s hold so the report already in flight — which still
        # carries the OLD selection — cannot flip the answer back.
        self.state.ams_firmware_status = "SWITCHING"
        self.state.ams_firmware_idx_sel = int(firmware_idx)
        self.state.ams_settings_hold["ams_firmware_switch"] = time.time()
        logger.info(
            "[%s] ams_firmware_switch: firmware_idx=%s seq=%s",
            self.serial_number,
            firmware_idx,
            seq,
        )
        return True, seq

    def ams_reset_sequence(self) -> tuple[bool, str | None]:
        """BS ``DevFilaSystem::CtrlAmsReset`` (DevFilaSystemCtrl.cpp:11).

        Resets the AMS ID sequence. The dialog flow expects the user to
        physically disconnect + reconnect AMS units in their desired order
        AFTER this is sent — there's no order array on the wire.
        """
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot send ams_reset: not connected", self.serial_number)
            return False, None

        self._sequence_id += 1
        seq = str(self._sequence_id)
        command = {
            "print": {
                "command": "ams_reset",
                "sequence_id": seq,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        logger.info("[%s] ams_reset_sequence: seq=%s", self.serial_number, seq)
        return True, seq

    def extrusion_cali_sel(
        self,
        ams_id: int,
        tray_id: int,
        cali_idx: int,
        filament_id: str,
        nozzle_diameter: str = "0.4",
    ) -> bool:
        """Set calibration profile (K value) for an AMS slot.

        This command selects a K profile from the printer's calibration list.
        Use cali_idx=-1 to use the default K value (0.020).

        Note: Do NOT send setting_id in this command - BambuStudio never includes
        it, and adding it causes the firmware to mislink the profile on X1C/P1S.

        Args:
            ams_id: AMS unit ID (0-3 for regular AMS, 128-135 for HT AMS)
            tray_id: Tray ID within the AMS (0-3)
            cali_idx: Calibration profile index (-1 for default)
            filament_id: Filament preset ID (same as tray_info_idx)
            nozzle_diameter: Nozzle diameter string (e.g., "0.4")

        Returns:
            True if command was sent, False otherwise
        """
        if self._refuse_slot_outside_rack("extrusion_cali_sel", ams_id, tray_id):
            return False
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set calibration: not connected", self.serial_number)
            return False

        # Calculate mqtt IDs based on AMS type.
        # IMPORTANT: extrusion_cali_sel uses GLOBAL tray_id (unlike ams_filament_setting
        # which uses LOCAL).  BambuStudio confirms: tray_id = ams_id * 4 + slot.
        layout = self.tray_layout()
        if layout.direct_rack and (ams_id == EXTERNAL_AMS_ID or is_zmulti(layout.ams_type(ams_id))):
            # A direct rack's slot (Studio ``AMSMaterialsSetting``, ``AMS:2364-2404``): the
            # global tray (rack slot k → 28 + k / 37 + k, input v → v), its unit and slot
            # (an input: slot 0), no ``nozzle_pos``; the diameter is the toolhead hotend's
            # (``GetNozzleDiameter(0)``), as Studio sends it.
            global_tray = layout.global_tray_id(ams_id, tray_id)
            if layout.is_external(global_tray):
                mqtt_ams_id, mqtt_tray_id, slot_id = global_tray, global_tray, 0
            else:
                mqtt_ams_id, mqtt_tray_id, slot_id = ams_id, global_tray, tray_id
            toolhead = self.state.nozzles[0].nozzle_diameter if self.state.nozzles else None
            if toolhead:
                nozzle_diameter = str(toolhead)
        elif ams_id == 255:
            # External spool: extrusion_cali_sel uses GLOBAL tray_id (unlike
            # ams_filament_setting which uses LOCAL tray_id=0).
            vt_tray = self.state.raw_data.get("vt_tray", []) if self.state.raw_data else []
            if len(vt_tray) > 1:
                # Dual external slots (H2D): each ext slot is its own virtual AMS unit
                # Confirmed from BambuStudio logs: ext-R sends ams_id=255, tray_id=255
                mqtt_ams_id = external_tray_id(tray_id)
                mqtt_tray_id = external_tray_id(tray_id)
            else:
                # Single-external (X1C / P1S / A1 / A1 mini / P1P):
                # VIRTUAL_TRAY_MAIN_ID per BambuStudio DevDefs.h.
                # Earlier code used 254 historically; firmware tolerated it
                # but it's out-of-spec (BS DevCalib.cpp:188-200 routes 254
                # to vt_slot[1] which only exists on H2D — non-H2D ack
                # falls into the else-branch parser path and never updates
                # the slot's local cali_idx cache).
                mqtt_ams_id = 255
                mqtt_tray_id = 255
            slot_id = 0
        elif (_a2l := a2l_lite_wire_ids(ams_id, tray_id)) is not None:
            # A2L AMS-Lite: physical unit 16 + local slot are confirmed; the
            # GLOBAL tray_id this command wants (physical 16*4+slot) is
            # extrapolated (no A2L cali_sel capture yet) — see a2l_lite_wire_ids.
            mqtt_ams_id, slot_id, mqtt_tray_id = _a2l
        elif ams_id <= 3:
            mqtt_ams_id = ams_id
            mqtt_tray_id = legacy_tray_index(ams_id, tray_id)
            slot_id = tray_id
        elif is_ams_ht_id(ams_id):
            mqtt_ams_id = ams_id
            mqtt_tray_id = tray_id
            slot_id = 0
        else:
            mqtt_ams_id = ams_id
            mqtt_tray_id = tray_id
            slot_id = 0

        command = {
            "print": {
                "command": "extrusion_cali_sel",
                "cali_idx": cali_idx,
                "filament_id": filament_id,
                "nozzle_diameter": nozzle_diameter,
                "ams_id": mqtt_ams_id,
                "tray_id": mqtt_tray_id,
                "slot_id": slot_id,
                "sequence_id": "0",
            }
        }

        command_json = json.dumps(command)
        logger.info(
            f"[{self.serial_number}] Publishing extrusion_cali_sel: AMS {ams_id}, tray {tray_id}, cali_idx={cali_idx}"
        )
        logger.debug("[%s] extrusion_cali_sel command: %s", self.serial_number, command_json)
        self._client.publish(self.topic_publish, command_json, qos=1)
        return True

    def extrusion_cali_set(
        self,
        tray_id: int,
        k_value: float,
        nozzle_diameter: str = "0.4",
        nozzle_temp: int = 220,
        filament_id: str = "",
        setting_id: str = "",
        name: str = "",
        cali_idx: int = -1,
        *,
        nozzle_id: str | None = None,
        extruder_id: int = 0,
        n_coef: float | str | None = None,
        nozzle_pos: int | None = None,
        nozzle_sn: str | None = None,
        ams_id: int = 0,
        slot_id: int = 0,
    ) -> bool:
        """Directly set K value (pressure advance) for a tray.

        Uses the filaments array format required by current firmware — Studio's
        ``command_set_pa_calibration`` (``DeviceManager.cpp:2113-2152``).

        Args:
            tray_id: Global tray ID (``utils/tray_ids``)
            k_value: Pressure advance K value (e.g., 0.020)
            nozzle_diameter: Nozzle diameter string (e.g., "0.4")
            nozzle_temp: Nozzle temperature for calibration reference
            filament_id: Filament preset ID (e.g., "GFA02")
            setting_id: Setting ID (e.g., "GFSA02_07")
            name: Profile display name
            cali_idx: Calibration index (-1 for new)
            nozzle_id: The calibrated nozzle's id, ``H<flow>00-<d>`` (Studio's
                ``_generate_nozzle_id``: a High Flow nozzle is ``HH``, a TPU285 one
                ``HT``); a Standard one when not given.
            extruder_id: The calibrated extruder.
            n_coef: Studio sends "0.0" for a manual result and the result's own
                value for an automatic one; not given (the slot's direct K value,
                which has no Studio twin on a versioned firmware) keeps 1.4.
            nozzle_pos / nozzle_sn: A direct rack's hotend (``0x10 + addr``), sent
                when known (``nozzle_pos_id >= 0``).

        On a direct rack the row also names its unit and slot (BS62 fills them,
        ``CalibrationWizardSavePage.cpp:1053-1061``): a rack slot ``{32 | 33, k}``,
        an input ``{v, 0}``. Elsewhere they are the caller's ``ams_id`` / ``slot_id``
        — an automatic result's own, as Studio forwards the printer's answer; 0 / 0
        otherwise (``PACalibResult``'s defaults, which a manual save leaves).
        ``slot_id`` always goes out and ``cali_idx`` only when it names a row
        (``>= 0``), as ``command_set_pa_calibration`` builds them (X2D capture,
        2026-12-03).

        Returns:
            True if command was sent, False otherwise
        """
        layout = self.tray_layout()
        if layout.direct_rack and not layout.accepts_slot(*layout.slot_key(tray_id)):
            logger.info("[%s] extrusion_cali_set for tray %s not sent: no such slot", self.serial_number, tray_id)
            return False
        if not self._client or not self.state.connected:
            logger.warning("[%s] Cannot set K value: not connected", self.serial_number)
            return False

        nozzle_id = nozzle_id or f"HS00-{nozzle_diameter}"

        # A2L AMS-Lite: a normalised global tray (24-27) must go out as the
        # physical global (extrapolated 64-67; see a2l_lite_wire_ids). ams_id
        # stays 0 (hardcoded, as for every other unit here).
        wire_tray_id = tray_id
        if 0 <= tray_id <= 253 and (_a2l := a2l_lite_wire_ids(regular_slot_key(tray_id)[0], tray_id)) is not None:
            wire_tray_id = _a2l[2]
        wire_ams_id, wire_slot_id = ams_id, slot_id
        if layout.direct_rack:
            if layout.is_external(tray_id):
                wire_ams_id, wire_slot_id = tray_id, 0
            else:
                wire_ams_id, wire_slot_id = layout.slot_key(tray_id)

        if n_coef is None:
            n_coef_text = "1.400000"
        elif isinstance(n_coef, str):
            n_coef_text = n_coef
        else:
            n_coef_text = f"{float(n_coef):.6f}"

        filament_entry = {
            "ams_id": wire_ams_id,
            **({"cali_idx": cali_idx} if cali_idx is not None and cali_idx >= 0 else {}),
            "extruder_id": extruder_id,
            "filament_id": filament_id,
            "k_value": f"{k_value:.6f}",
            "n_coef": n_coef_text,
            "name": name,
            "nozzle_diameter": nozzle_diameter,
            "nozzle_id": nozzle_id,
            "setting_id": setting_id,
            "tray_id": wire_tray_id,
            "slot_id": wire_slot_id,
            **_nozzle_pos_fields(nozzle_pos, nozzle_sn),
        }

        # A sequence id of its own. Reusing the counter's current value handed this
        # write the id of the previous command — often set_kprofile's, which waits
        # for its ACK under that id, and the wire command is the same, so this
        # write's answer was read as the other write's.
        self._sequence_id += 1
        command = {
            "print": {
                "command": "extrusion_cali_set",
                "filaments": [filament_entry],
                "nozzle_diameter": nozzle_diameter,
                "sequence_id": str(self._sequence_id),
            }
        }

        command_json = json.dumps(command)
        logger.info("[%s] Publishing extrusion_cali_set: tray %s, k_value=%s", self.serial_number, tray_id, k_value)
        logger.debug("[%s] extrusion_cali_set command: %s", self.serial_number, command_json)
        self._client.publish(self.topic_publish, command_json, qos=1)
        return True

    # ---------- Filament Calibration wizard (m062 / Plan 1) ----------

    def extrusion_cali_start(
        self,
        *,
        nozzle_diameter: float,
        cali_mode: int,
        filaments: list[dict],
    ) -> tuple[bool, str | None]:
        """Start PA calibration — Bambu Studio's ``command_start_pa_calibration``.

        ``print.command=extrusion_cali``, ``mode`` 0 = automatic, 1 = manual; the
        top-level ``nozzle_diameter`` is the first filament's, through BS's
        ``to_string_nozzle_diameter``. Each filament carries exactly BS's eleven
        keys — ``tray_id``, ``extruder_id``, ``bed_temp``, ``filament_id``,
        ``setting_id``, ``nozzle_temp``, ``ams_id``, ``slot_id``, ``nozzle_id``,
        ``nozzle_diameter`` and ``max_volumetric_speed`` as ``std::to_string(float)``
        (six decimals). Whatever else the caller keeps on its dicts (the flow
        ratio, a rack hotend) stays out of the command.
        """
        if not self._client or not self.state.connected:
            return False, None
        from backend.app.services.calibration_constants import to_string_nozzle_diameter

        def bs_float(value) -> str:
            try:
                return f"{float(value):f}"
            except (TypeError, ValueError):
                return str(value)

        entries = [
            {
                "tray_id": f.get("tray_id"),
                "extruder_id": f.get("extruder_id", 0),
                "bed_temp": f.get("bed_temp"),
                "filament_id": f.get("filament_id", ""),
                "setting_id": f.get("setting_id") or "",
                "nozzle_temp": f.get("nozzle_temp"),
                "ams_id": f.get("ams_id"),
                "slot_id": f.get("slot_id"),
                "nozzle_id": f.get("nozzle_id", ""),
                "nozzle_diameter": f.get("nozzle_diameter") or to_string_nozzle_diameter(float(nozzle_diameter)),
                "max_volumetric_speed": bs_float(f.get("max_volumetric_speed", "")),
            }
            for f in filaments
        ]
        self._sequence_id += 1
        seq = str(self._sequence_id)
        payload = {
            "print": {
                "command": "extrusion_cali",
                "sequence_id": seq,
                "nozzle_diameter": to_string_nozzle_diameter(float(nozzle_diameter)),
                "mode": cali_mode,
                "filaments": entries,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(payload), qos=1)
        self.state.extrusion_cali_session_id = seq
        self.state.extrusion_cali_status = "running"
        self.state.extrusion_cali_kind = "pa"
        self.state.extrusion_cali_nozzle = str(nozzle_diameter)
        self.state.extrusion_cali_results = []
        return True, seq

    def flow_rate_cali_start(
        self,
        *,
        nozzle_diameter: float,
        filaments: list[dict],
    ) -> tuple[bool, str | None]:
        """Start the automatic flow-rate calibration — Bambu Studio's ``flowrate_cali``.

        ``command_start_flow_ratio_calibration`` (``DeviceManager.cpp:2235-2279``):
        the first filament's ``tray_id`` on top, and per filament ``tray_id``,
        ``bed_temp``, ``filament_id``, ``setting_id``, ``nozzle_temp``,
        ``def_flow_ratio`` (the filament's current flow ratio, a string),
        ``max_volumetric_speed``, ``extruder_id``, ``ams_id``, ``slot_id``. It used
        to go out as ``extrusion_cali`` — the pressure-advance verb — on every
        printer. The result is read back with ``flowrate_get_result``.
        """
        if not self._client or not self.state.connected or not filaments:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        entries = [
            {
                "tray_id": f.get("tray_id"),
                "bed_temp": f.get("bed_temp"),
                "filament_id": f.get("filament_id", ""),
                "setting_id": f.get("setting_id", ""),
                "nozzle_temp": f.get("nozzle_temp"),
                "def_flow_ratio": f"{float(f.get('flow_rate', f.get('def_flow_ratio', 0.98)) or 0.98):.6f}",
                "max_volumetric_speed": str(f.get("max_volumetric_speed", "")),
                "extruder_id": f.get("extruder_id", 0),
                "ams_id": f.get("ams_id"),
                "slot_id": f.get("slot_id"),
            }
            for f in filaments
        ]
        payload = {
            "print": {
                "command": "flowrate_cali",
                "sequence_id": seq,
                "tray_id": entries[0]["tray_id"],
                "nozzle_diameter": str(nozzle_diameter),
                "filaments": entries,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(payload), qos=1)
        self.state.extrusion_cali_session_id = seq
        self.state.extrusion_cali_status = "running"
        self.state.extrusion_cali_kind = "flow"
        self.state.extrusion_cali_nozzle = str(nozzle_diameter)
        self.state.extrusion_cali_results = []
        return True, seq

    def flow_rate_query_result(self, *, nozzle_diameter: str) -> bool:
        """``flowrate_get_result {nozzle_diameter}`` (``DeviceManager.cpp:2281-2288``); the reply fills the results."""
        if not self._client or not self.state.connected:
            return False
        self._sequence_id += 1
        command = {
            "print": {
                "command": "flowrate_get_result",
                "sequence_id": str(self._sequence_id),
                "nozzle_diameter": nozzle_diameter,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(command), qos=1)
        return True

    def _query_auto_cali_result(self) -> None:
        """Ask for the result of the automatic calibration that just ended, as Studio does."""
        nozzle = self.state.extrusion_cali_nozzle or ""
        try:
            if self.state.extrusion_cali_kind == "flow":
                self.flow_rate_query_result(nozzle_diameter=nozzle)
            elif self.state.extrusion_cali_kind == "pa":
                # A direct rack asks every diameter (BS ``nozzle_diameter: ""``).
                self.extrusion_cali_query_result(nozzle_diameter="" if self.direct_rack else nozzle)
        except Exception as e:  # noqa: BLE001 — never into the status push that ended the run
            logger.warning("[%s] could not ask for the calibration result: %s", self.serial_number, e)

    def _handle_flowrate_get_result(self, data: dict) -> None:
        """The automatic flow calibration's results (BS ``FlowrateGetResultParse``).

        Each row is ``{tray_id, nozzle_diameter, filament_id, setting_id,
        flow_ratio, confidence}``; the flow ratio rides in ``k_value``, where the
        save path reads a flow session's value.
        """
        filaments = data.get("filaments", [])
        if not isinstance(filaments, list):
            return
        results: list = []
        for f in filaments:
            if not isinstance(f, dict):
                continue
            try:
                results.append(
                    ExtrusionCaliResult(
                        tray_id=int(f.get("tray_id", 0)),
                        ams_id=int(f.get("ams_id", 0) or 0),
                        slot_id=int(f.get("slot_id", 0) or 0),
                        nozzle_diameter=float(f.get("nozzle_diameter") or self.state.extrusion_cali_nozzle or 0.4),
                        filament_id=str(f.get("filament_id", "")),
                        setting_id=str(f.get("setting_id", "") or ""),
                        k_value=float(f.get("flow_ratio", 0.0) or 0.0),
                        confidence=int(f.get("confidence", 0)),
                    )
                )
            except (ValueError, TypeError):
                pass
        self.state.extrusion_cali_results = results
        self.state.extrusion_cali_status = "completed"

    def extrusion_cali_query_history(
        self,
        *,
        nozzle_diameter: float,
        extruder_id: int = 0,
    ) -> tuple[bool, str | None]:
        """Ask printer for current PA history. Reply pushes back via
        ``extrusion_cali_get`` (handled by ``_on_message``).
        """
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        payload = {
            "print": {
                "command": "extrusion_cali_get",
                "sequence_id": seq,
                "nozzle_diameter": str(nozzle_diameter),
                "extruder_id": extruder_id,
            }
        }
        self._client.publish(self.topic_publish, json.dumps(payload), qos=1)
        return True, seq

    def extrusion_cali_query_result(
        self,
        *,
        nozzle_diameter: float,
    ) -> tuple[bool, str | None]:
        """Ask printer for auto-cali result (X1 lidar batches).

        Reply lands in ``extrusion_cali_get_result`` push (handled by
        ``_on_message`` → ``state.extrusion_cali_results``).
        """
        if not self._client or not self.state.connected:
            return False, None
        self._sequence_id += 1
        seq = str(self._sequence_id)
        payload = {
            "print": {
                "command": "extrusion_cali_get_result",
                "sequence_id": seq,
                "nozzle_diameter": str(nozzle_diameter),
            }
        }
        self._client.publish(self.topic_publish, json.dumps(payload), qos=1)
        return True, seq
