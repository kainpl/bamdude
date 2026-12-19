import asyncio
import concurrent.futures
import contextvars
import logging
import math
import re
import secrets
import time
import traceback
from collections.abc import Awaitable, Callable
from contextlib import contextmanager

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.tasks import spawn_background_task
from backend.app.models.printer import Printer
from backend.app.schemas.printer import AirductFan, AMSDryingZone, AMSTray, AmsTrayActual, AMSUnit
from backend.app.services import ams_advertised_overlay as _overlay, print_mapping_projection as _print_mapping
from backend.app.services.bambu_mqtt import (
    FAN_CTRL,
    BambuMQTTClient,
    DryingCycleEnd,
    PrinterState,
    airduct_fan_control,
    airduct_mode_effective,
    airduct_parts_effective,
    get_stage_name,
)
from backend.app.services.panda_breath import panda_breath_service
from backend.app.utils.ams_drying import is_countdown_parked
from backend.app.utils.ams_humidity import ams_humidity_percent
from backend.app.utils.fila_switch import extruder_slots_payload, inlet_bindings, switch_ready
from backend.app.utils.kprofile_lookup import build_slot_k_resolver
from backend.app.utils.model_compatibility import effective_model_for_state
from backend.app.utils.printer_configs import airduct_fan_label, get_device_support_flags, is_bed_slinger
from backend.app.utils.printer_storage import storage_capability_for
from backend.app.utils.temperature_limits import limits_for
from backend.app.utils.timelapse import capability_for as timelapse_capability_for
from backend.app.utils.tray_ids import (
    AmsType,
    TrayLayout,
    external_slot_index,
    global_tray_id,
    is_ams_ht_id,
    is_zmulti,
    split_wire_slot,
    unit_type,
    wire_local_slot,
)

#: ``(printer_id, record life)`` of the client session whose callback this task runs (``_run_for_client``).
#: A callback that awaited across a deletion of its record must not reach the printer created with the
#: same id: ``session_still_lives`` asks it, and the client/status readers refuse such a session (spec
#: gh109-o1 r2 R6). Inherited by tasks the callback starts.
_session_life: contextvars.ContextVar[tuple[int, int] | None] = contextvars.ContextVar(
    "bamdude_session_life", default=None
)

logger = logging.getLogger(__name__)

# How long a macro wait tolerates a dropped connection before giving up. These
# links flap: one farm's support log shows 11 disconnects and 20 reconnects in
# 9h24m, four of them ``rc=Unspecified error``. Long enough to ride that out,
# short enough that a genuinely dead printer is not waited on for minutes.
MACRO_DISCONNECT_GRACE_SECONDS = 30.0

# How long ``connect_printer`` waits for paho's first ``_on_connect`` before it answers
# False (rationale at the poll). Read when the poll runs, so a test whose printer can
# never be reached shortens it instead of spending the full ten seconds.
CONNECT_CONFIRM_SECONDS = 10.0
_CONNECT_CONFIRM_POLL_SECONDS = 0.1


async def _sync_kprofiles_for_printer(printer_id: int) -> None:
    """Async coroutine wired into ``on_kprofiles_changed``: opens a fresh
    DB session and pulls the printer's live K-profile list into the
    ``filament_calibration`` cache. Wraps :func:`sync_printer_kprofiles_to_cache`
    so callers don't need to construct a session themselves."""
    from backend.app.core.database import async_session
    from backend.app.models.filament_calibration import FilamentCalibration
    from backend.app.services.calibration_service import sync_printer_kprofiles_to_cache
    from backend.app.services.kprofile_autolink import propagate_calibration_to_spools

    try:
        async with async_session() as db:
            await sync_printer_kprofiles_to_cache(db=db, printer_id=printer_id)
            # Re-link spools whose resolved filament_id matches any of this
            # printer's calibrations (fresh K-profiles auto-attach to spools).
            fids = set(
                (
                    await db.execute(
                        select(FilamentCalibration.filament_id).where(FilamentCalibration.printer_id == printer_id)
                    )
                )
                .scalars()
                .all()
            )
            await propagate_calibration_to_spools(db=db, printer_id=printer_id, filament_ids=fids)
            await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("Auto-sync/link of K-profiles for printer %s failed: %s", printer_id, e)


async def store_request_topic_verdict(
    db: AsyncSession, printer_id: int, serial_number: str, firmware: str | None
) -> None:
    """Write the firmware a printer refused the request-topic subscription on (``None``: forget it).

    The only writer of ``printers.request_topic_refused_firmware``. The row is addressed by its id
    AND its serial number: SQLite hands a deleted printer's id to the next one, and a verdict about
    one machine must never land on another.
    """
    await db.execute(
        update(Printer)
        .where(Printer.id == printer_id, Printer.serial_number == serial_number)
        .values(request_topic_refused_firmware=firmware)
    )
    await db.commit()


async def _store_request_topic_verdict(printer_id: int, serial_number: str, firmware: str | None) -> None:
    from backend.app.core.database import async_session

    try:
        async with async_session() as db:
            await store_request_topic_verdict(db, printer_id, serial_number, firmware)
    except Exception as e:  # noqa: BLE001 -- best effort: the next start probes once more
        logger.warning("Could not store the request topic verdict of printer %s: %s", printer_id, e)


async def _prime_kprofile_tables(printer_id: int, diameters: list[str]) -> int:
    """Read the calibration table of each fitted nozzle, once per connection.

    Wired into the client's ``on_kprofile_tables_due``. The replies are filed
    per diameter by the client and reach the cache through the ordinary
    ``on_kprofiles_changed`` → :func:`_sync_kprofiles_for_printer` path; this
    only makes sure they are asked for. ``get_kprofiles`` rather than a bare
    publish because it waits for the reply and retries — the printer is known
    to ignore a K-profile request now and then.

    A nozzle the printer did not answer for is NOT read (``KProfileReadError``,
    upstream 080d866fb): it is not counted, not logged as "0 profiles", and the
    client is told the read is still owed — otherwise the connection's one
    attempt is spent and nothing binds a calibration on that nozzle until some
    later reply happens to arrive.

    Returns the number of diameters that were read.
    """
    from backend.app.services.bambu_mqtt import KProfileReadError

    client = printer_manager.get_client(printer_id)
    if client is None or not client.state.connected:
        return 0
    read = 0
    unread = False
    for diameter in diameters:
        try:
            profiles = await client.get_kprofiles(nozzle_diameter=diameter, max_retries=2)
        except KProfileReadError as e:
            unread = True
            logger.warning("[Printer %s] K-profile table for nozzle %s was not read: %s", printer_id, diameter, e)
            continue
        except Exception as e:  # noqa: BLE001 — costs this nozzle its table, never the connection
            logger.warning("[Printer %s] Could not read the K-profile table for nozzle %s: %s", printer_id, diameter, e)
            continue
        read += 1
        logger.info("[Printer %s] Read K-profile table for nozzle %s: %d profiles", printer_id, diameter, len(profiles))
    if unread:
        client.rearm_fitted_kprofile_tables()
    return read


# Models that have a real chamber temperature sensor
# Based on Home Assistant Bambu Lab integration
# P1P/P1S and A1/A1Mini do NOT have chamber temp sensors
# Includes both display names and internal codes from MQTT/SSDP
# ⚠️ A list, not the mirrored config's ``support_chamber``: that flag is the enclosure, and
# the P1S has it set with no sensor in it.
CHAMBER_TEMP_SUPPORTED_MODELS = frozenset(
    [
        # Display names
        "X1",
        "X1C",
        "X1E",  # X1 series
        "X2D",  # X2 series
        "P2S",  # P2 series
        "H3C",  # H3 series – its chamber heater runs on this sensor
        "P3C",  # P3 series – reports its chamber like the P2S (upstream #3737)
        "H2C",
        "H2D",
        "H2DPRO",
        "H2S",  # H2 series
        # Internal codes (from MQTT/SSDP)
        "BL-P001",  # X1C
        "BL-P002",  # X1 — was missing while its sibling was here, so a printer
        # identified by the raw code rather than the display name lost its
        # chamber reading from the card, the status API and the history, silently.
        "C13",  # X1E
        "N6",  # X2D
        "O1D",  # H2D
        "O1C",  # H2C
        "O1C2",  # H2C (dual nozzle variant)
        "O1S",  # H2S
        "O1E",  # H2D Pro
        "O2D",  # H2D Pro (alternate code)
        "N7",  # P2S
        "N10",  # H3C
        "N11",  # P3C
    ]
)

# Models that may incorrectly report stg_cur=0 when idle (firmware bug)
# Based on Home Assistant Bambu Lab integration observations
# See: https://github.com/greghesp/ha-bambulab/blob/main/custom_components/bambu_lab/pybambu/models.py
A1_MODELS = frozenset(
    [
        # Display names
        "A1",
        "A1 MINI",
        "A1-MINI",
        "A1MINI",
        # Internal codes (from MQTT/SSDP)
        "N1",  # A1 Mini
        "N2S",  # A1
    ]
)

# Models affected by the stg_cur=0 idle bug (firmware reports stg_cur=0 when idle,
# which maps to "Printing" in STAGE_NAMES and overrides the correct IDLE state)
STG_CUR_IDLE_BUG_MODELS = A1_MODELS | frozenset(
    [
        # Display names
        "P1P",
        "P1S",
        # Internal codes (from MQTT/SSDP)
        "C11",  # P1P
        "C12",  # P1S
    ]
)


def _norm_model(model: str | None) -> str:
    """Normalise a model name for set membership.

    ⚠️ **Internal spaces too**, not just the ends. The three chamber
    sets used ``model.strip().upper()``, which leaves the space in the middle of
    ``"H2D Pro"`` — and ``"H2D Pro"`` is exactly what ``PRINTER_MODEL_ID_MAP``
    emits, while the set spells it ``H2DPRO``. So the H2D Pro answered False to
    every chamber question and preheat never heated its chamber; ``X1 Carbon``
    failed the same way. Matches ``ams_capabilities._norm`` and
    ``printer_configs._norm``, which already got this right.

    ⚠️ Spaces only — **hyphens are load-bearing here.** The internal codes in
    these sets are spelled ``BL-P001`` / ``BL-P002``, and the A1 set lists
    ``A1-MINI`` explicitly. Stripping hyphens the way ``ams_capabilities._norm``
    does would silently unmatch every X1-family internal code; those sets
    tolerate it because they are written without hyphens, and these are not.
    """
    if not model:
        return ""
    return model.strip().upper().replace(" ", "")


def supports_chamber_temp(model: str | None) -> bool:
    """Check if a printer model has a real chamber temperature sensor.

    P1P, P1S, A1, and A1Mini do NOT have chamber temp sensors.
    The 'chamber_temper' value they report is meaningless.
    """
    return _norm_model(model) in CHAMBER_TEMP_SUPPORTED_MODELS


# Models with an ACTIVE chamber heater (chamber temp raisable via set_ctt, not just
# readable). Deliberately a subset of CHAMBER_TEMP_SUPPORTED_MODELS: X1/X1C/P2S report
# chamber temp but heat the chamber only passively via bed radiation, so they are
# sensor-capable but NOT heater-capable. X1E has a heater but no airduct flap; P2S has
# an airduct flap but no heater — the three chamber sets are intentionally distinct.
# Used by the preheat / heat-soak stage (#1468) to decide whether to send set_ctt.
CHAMBER_HEATER_MODELS = frozenset(
    [
        # Display names
        "X1E",
        "X2D",
        "H2C",
        "H2D",
        "H2DPRO",
        "H2S",
        "H3C",
        # Internal codes (from MQTT/SSDP)
        "C13",  # X1E
        "N6",  # X2D
        "O1C",  # H2C
        "O1C2",  # H2C (dual nozzle variant)
        "O1D",  # H2D
        "O1E",  # H2D Pro
        "O2D",  # H2D Pro (alternate code)
        "O1S",  # H2S
        "N10",  # H3C
    ]
)


def supports_chamber_heater(model: str | None) -> bool:
    """Check if a printer model has an ACTIVE chamber heater (set_ctt-controllable),
    not merely a chamber temperature sensor.

    Distinct from ``supports_chamber_temp``: X1/X1C/P2S read chamber temp but warm the
    chamber only passively via bed radiation, so they are sensor-capable but not
    heater-capable. The preheat / heat-soak stage (#1468) sends set_ctt only on models in
    this set; sensor-only models wait for radiant warm-up, no-sensor models soak on a timer.

    **Answered from the mirrored config.** ``support_chamber_temp_edit`` is
    exactly this question, and its value across the shipped files reproduces
    the hardcoded set exactly — X1E, X2D, H2C, H2D, H2D Pro, H2S, H3C — so the
    set was a transcription with nothing of its own to say. The list is kept
    only as the fallback for a model we ship no config for.
    """
    cfg = get_device_support_flags(model)
    if "support_chamber_temp_edit" in cfg:
        return bool(cfg["support_chamber_temp_edit"])
    return _norm_model(model) in CHAMBER_HEATER_MODELS


# Models with a cooling / heating airduct flap. Same set as the PrintersPage airduct
# toggle (P2S, X2D, H2D, H2C, H2S, H2D Pro). X1E has a chamber heater but NO airduct flap
# (fixed front-door inlet); P2S has an airduct flap but no active heater. The preheat
# stage cares about the heater∩airduct intersection: when set_ctt fires it must also assert
# heating mode, otherwise the default cooling flap actively vents and fights the heater.
CHAMBER_AIRDUCT_MODELS = frozenset(
    [
        # Display names
        "P2S",
        "X2D",
        "H2C",
        "H2D",
        "H2DPRO",
        "H2S",
        # Internal codes (from MQTT/SSDP)
        "N7",  # P2S
        "N6",  # X2D
        "O1C",  # H2C
        "O1C2",  # H2C (dual nozzle variant)
        "O1D",  # H2D
        "O1E",  # H2D Pro
        "O2D",  # H2D Pro (alternate code)
        "O1S",  # H2S
    ]
)


def supports_airduct(model: str | None) -> bool:
    """Check if a printer model has a cooling / heating airduct mode toggle.

    Distinct from ``supports_chamber_heater`` — P2S has the airduct toggle but no active
    heater, and X1E has the heater but no airduct. The preheat stage flips the flap to
    heating before energising the chamber (cooling mode vents it and fights the heater).

    ⚠️ Stays a model list on purpose: **the mirrored configs do not answer this
    one.** N6 (X2D), N7 (P2S), N10 (H3C) and N11 (P3C) carry a ``fan`` block;
    the H2 family has none at all, yet those machines do have the duct. See
    ``inv-per-model-capability-from-mirrored-config`` — a hardcoded set is
    legitimate where the data is silent, provided it says so.

    H3C and P3C are deliberately absent although they have the duct: there the
    print's own start G-code switches it (``M145 P1`` / ``M145 P0``) and Bambu
    Studio never sends ``set_airduct`` — the preheat sends ``set_ctt`` only and
    the printer turns to heating at its switch threshold (N01 stage C, owner
    2026-11-28: as Studio).
    """
    return _norm_model(model) in CHAMBER_AIRDUCT_MODELS


def has_stg_cur_idle_bug(model: str | None) -> bool:
    """Check if a printer model may incorrectly report stg_cur=0 when idle.

    Some firmware versions report stg_cur=0 (which maps to "Printing")
    even when the printer is idle. Originally observed on A1/A1 Mini via the
    Home Assistant Bambu Lab integration, also confirmed on P1S.
    """
    if not model:
        return False
    model_upper = model.strip().upper()
    return model_upper in STG_CUR_IDLE_BUG_MODELS


# BS ``MachineObject::is_in_printing_status`` (DeviceManager.cpp) — the four
# gcode_state values that mean "this machine has a job on it". Note SLICING and
# PREPARE: a print being prepared is already heating and positioning, which is
# exactly when homing or jogging does the most damage. An earlier, narrower
# version of this rule lived in ``firmware_batch._is_printing`` as
# ``("RUNNING", "PAUSE")`` and let PREPARE through.
BUSY_PRINT_STATES = frozenset({"RUNNING", "PAUSE", "SLICING", "PREPARE"})


def is_printer_busy(printer_id: int) -> bool:
    """Whether the printer has a job on it, so physical commands must be refused.

    BS can answer this question in the UI — it is a single-window desktop app,
    and a greyed-out button is a sufficient guard. Ours is an HTTP surface
    reachable by API key, by the Telegram bot and by a browser tab left open
    since before the print started, so the answer has to live on the server.

    A printer we have no client for is **not** reported busy: "unknown" is
    already handled by the connection check every caller does first, and
    answering True here would turn a disconnect into a permanent refusal.
    """
    client = printer_manager.get_client(printer_id)
    if not client or not client.state:
        return False
    return client.state.state in BUSY_PRINT_STATES


# ``is_bed_slinger`` moved to ``utils.printer_configs``, beside the
# ``printer_arch`` value it reads — ``bambu_mqtt`` needs the same flip for the
# axis jog and cannot import this module back. Import it from there; a second
# copy of a rule that decides which way a nozzle moves is not an option, and
# neither is a re-export that hides where it lives.


# Minimum firmware versions for AMS drying support (confirmed via capture testing)
# Keys are exact model names (upper-cased). Do NOT use substring matching - it would
# incorrectly gate X1E (matched by "X1") and H2D Pro (matched by "H2D").
_DRYING_MIN_FIRMWARE: dict[str, str] = {
    "H2D": "01.02.30.00",
    "H2S": "01.02.00.00",
    "X1": "01.09.00.00",
    "X1C": "01.09.00.00",
    # P1P/P1S deliberately absent (upstream #2533): the 01.08 floor was when P1
    # firmware gained AMS 2 Pro *support*, not remote drying, and it was never
    # verified against a live P1. See _DRYING_SCREEN_ONLY_MODELS below.
    "P2S": "01.02.00.00",
    "N7": "01.02.00.00",  # P2S internal model code
    "H2C": "01.02.00.00",  # AMS drying enabled at this floor (#1624)
    "O1C": "01.02.00.00",  # H2C SSDP model code (single nozzle)
    "O1C2": "01.02.00.00",  # H2C SSDP model code (dual nozzle)
}
# Models that definitely don't support AMS drying (no AMS 2 Pro / AMS-HT compatibility)
_DRYING_UNSUPPORTED_MODELS = frozenset({"A1", "A1MINI", "A1-MINI", "A1 MINI", "O1S", "N1", "N2S"})

# Models whose AMS *can* dry, but ONLY from the printer's own touchscreen (upstream
# #2533). Bambu's P1 manual is explicit: "P1S connected AMS drying functions may only
# be controlled from the P1S screen." The firmware still answers
# ``ams_filament_drying`` with result: success and then discards it, so nothing we
# publish can start (or stop) a cycle on any P1 firmware — which is why P1P/P1S are
# no longer firmware-gated in _DRYING_MIN_FIRMWARE.
#
# Distinct from _DRYING_UNSUPPORTED_MODELS: an A1 has no drying-capable AMS at all,
# a P1S has one it just can't be told to use. The UI needs to tell those apart, so
# it keeps the control visible-but-disabled here rather than dropping it.
#
# Internal SSDP codes sit alongside the display names because ``Printer.model`` holds
# whatever the printer or user gave us — same reason _DRYING_MIN_FIRMWARE carries "N7"
# and _DRY_WHILE_PRINTING_MIN_FIRMWARE carries "O1E"/"N6"/"BL-P001". C11=P1P, C12=P1S
# (see utils/printer_models.PRINTER_MODEL_ID_MAP). Without them a P1S row stored as
# "C12" falls through to the allow-by-default branch below with no gate at all.
_DRYING_SCREEN_ONLY_MODELS = frozenset({"P1P", "P1S", "C11", "C12"})


def drying_screen_only(model: str | None) -> bool:
    """True when the model's AMS dries only via the printer's own screen (#2533).

    Implies ``supports_drying() is False``. Published separately so the UI can say
    *where* to dry instead of silently hiding the control.
    """
    if not model:
        return False
    return model.strip().upper() in _DRYING_SCREEN_ONLY_MODELS


# Temperature keys the UI actually draws. ⚠️ ``state.temperatures`` is also
# WORKING MEMORY: it carries private bookkeeping (``_nozzle_target_set_time``)
# and derived flags (``nozzle_heating``) that no consumer outside this module
# should see. The full-status path hands out the whole dict to logged-in
# callers; the streaming overlay gets only this list, because an overlay token
# is a narrower grant than a login and must not pick up fields by accident as
# the dict grows.
DISPLAY_TEMPERATURE_KEYS = (
    "nozzle",
    "nozzle_target",
    "nozzle_2",
    "nozzle_2_target",
    "bed",
    "bed_target",
    "chamber",
    "chamber_target",
)


def display_temperatures(temperatures: dict | None, model: str | None) -> dict[str, float]:
    """Filter ``state.temperatures`` down to the readings a viewer is shown.

    ⚠️ Drops chamber readings on models without a real chamber sensor — P1P,
    P1S, A1 and A1 mini all report a meaningless ``chamber_temper`` — matching
    what ``printer_state_to_dict`` already does for the full status payload. The
    overlay must never put a measurement on screen that does not exist.
    """
    if not temperatures:
        return {}
    allow_chamber = supports_chamber_temp(model)
    out: dict[str, float] = {}
    for key in DISPLAY_TEMPERATURE_KEYS:
        if key.startswith("chamber") and not allow_chamber:
            continue
        value = temperatures.get(key)
        if value is None:
            continue
        try:
            out[key] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def uniform_tray_drying_hint(loaded_trays: list[tuple[str, object]]) -> tuple[str | None, int | None]:
    """Guess a running cycle's filament and target temperature from the trays.

    Bambu never echoes back which filament or temperature a drying cycle is
    running, so the badge normally reads the target cached when we sent the
    command. This is the fallback for when there is no record — drying started
    in a previous backend lifetime, or from the printer's own screen.

    ⚠️ It answers only when every loaded tray holds the SAME filament type. On a
    mixed unit the first tray is evidence of nothing: an AMS holding two PETG
    and two PLA spools, drying PLA at the 45 °C the user picked, was labelled
    "PETG @ 65°C" purely because slot 1 happened to hold PETG. Saying nothing
    and letting the badge show the countdown alone beats naming a temperature
    the cycle is not using.

    ⚠️ The temperature comes from the first slot that carries one, not from slot
    1 — a third-party spool in slot 1 has no RFID value, and giving up there
    threw away the answer the identical Bambu spool in slot 2 was holding.

    Args:
        loaded_trays: ``(tray_type, drying_temp)`` per tray, in slot order.
            Empty slots (falsy ``tray_type``) are ignored; ``drying_temp`` is
            the RFID-recommended value and may be missing or unparseable.

    Returns:
        ``(filament, temp)``, either of which may be None.
    """
    types = {str(tray_type) for tray_type, _ in loaded_trays if tray_type}
    if len(types) != 1:
        return None, None
    filament = next(iter(types))
    for tray_type, drying_temp in loaded_trays:
        if not tray_type or not drying_temp:
            continue
        try:
            return filament, int(drying_temp)
        except (TypeError, ValueError):
            continue
    return filament, None


def supports_drying(model: str | None, firmware: str | None) -> bool:
    """Check if a printer model supports AMS drying commands.

    Known models with confirmed min firmware get version-gated.
    Known unsupported models are blocked, as are screen-only models (#2533).
    All other models (H2D Pro, X1E, future models) are allowed -
    the command fails gracefully with result: "fail" if unsupported.
    """
    if not model:
        return False
    model_upper = model.strip().upper()
    if model_upper in _DRYING_UNSUPPORTED_MODELS:
        return False
    if model_upper in _DRYING_SCREEN_ONLY_MODELS:
        return False
    if model_upper in _DRYING_MIN_FIRMWARE:
        return bool(firmware and firmware >= _DRYING_MIN_FIRMWARE[model_upper])
    # For all other models: allow
    return True


# Minimum firmware versions for AMS "Print While Drying" — drying that runs CONCURRENTLY
# with an active print. Strictly stricter than _DRYING_MIN_FIRMWARE (idle drying). Verified
# against Bambu wiki release notes — the canonical phrasing on every supported model is
# "printing while filament is drying" / "Print While Drying". Models absent from the wiki
# release notes (A1, A1 Mini, P1*, X1 non-C, X1E) are intentionally excluded — the firmware
# will reject the command in those cases anyway via dry_sf_reason=[0] (TaskOccupied).
_DRY_WHILE_PRINTING_MIN_FIRMWARE: dict[str, str] = {
    "H2D": "01.03.00.00",
    "H2D PRO": "01.02.00.00",
    "H2DPRO": "01.02.00.00",
    "O1E": "01.02.00.00",  # H2D Pro SSDP code
    "O2D": "01.02.00.00",  # H2D Pro alternate code
    "H2C": "01.02.00.00",
    "O1C": "01.02.00.00",  # H2C SSDP code
    "O1C2": "01.02.00.00",  # H2C dual-nozzle SSDP code
    "H2S": "01.02.00.00",
    "X2D": "01.01.00.00",
    "N6": "01.01.00.00",  # X2D internal code
    "X1C": "01.11.02.00",
    "BL-P001": "01.11.02.00",  # X1C internal code
    "P2S": "01.02.00.00",
    "N7": "01.02.00.00",  # P2S internal code
    "A2L": "01.01.00.00",
    "N9": "01.01.00.00",  # A2L internal code
}


def supports_drying_while_printing(model: str | None, firmware: str | None) -> bool:
    """Check if a printer model+firmware supports running AMS drying CONCURRENTLY
    with an active print.

    Distinct from supports_drying() — that gates idle drying. This gate is strict:
    only models explicitly confirmed by Bambu wiki release notes are allowed.
    On unsupported models the firmware returns dry_sf_reason=[0] (TaskOccupied)
    while a print is running, so being conservative here costs nothing — the
    firmware is the ultimate arbiter, this gate just hides UI affordances.
    """
    if not model:
        return False
    model_upper = model.strip().upper()
    if model_upper not in _DRY_WHILE_PRINTING_MIN_FIRMWARE:
        return False
    return bool(firmware and firmware >= _DRY_WHILE_PRINTING_MIN_FIRMWARE[model_upper])


# AMS ``dry_sf_reason`` codes → human-readable blockers. Sourced from firmware
# observations in upstream #971. When one of these codes is present in an AMS
# push_status the firmware silently drops the drying command, so we surface
# them explicitly on the API route instead of returning a fake success.
DRYING_BLOCKING_REASONS: dict[int, str] = {
    0: "Printer is busy",
    1: "Insufficient power – too many AMS drying or external PSU required",
    2: "AMS is busy",
    3: "Filament is at the AMS outlet – retract it first",
    4: "AMS is already starting a drying cycle",
    5: "Not supported in 2D mode",
    6: "AMS is already drying",
    7: "AMS firmware is upgrading",
    8: "Plug in the external AMS power adapter to start drying",
}


# Power (1, 8) and filament at the AMS outlet (3) need the operator to go and do
# something; the other blockers clear on their own.
_POWER_BLOCKER_CODES = frozenset({1, 8})
_RETRACT_BLOCKER_CODE = 3


def first_drying_blocking_reason(ams_unit: dict | None) -> tuple[int, str] | None:
    """Return the blocking reason to report for an AMS unit's ``dry_sf_reason`` list.

    Returns ``(code, message)`` when at least one known blocker code is present,
    or ``None`` when the AMS is free to start drying. When several are present
    the choice is by priority — power, then filament at the outlet, then the
    first known code — not whichever the firmware listed first: naming an
    actionable one is more use, and the manual route, the scheduler and the
    button's tooltip must describe one blocked AMS the same way (upstream
    d37ce94f). Unknown / malformed codes are skipped (fail-open) so a future
    firmware addition doesn't break existing clients — they'll just see a
    regular drying-start error instead of a human-readable one.
    """
    if not ams_unit:
        return None
    codes: list[int] = []
    for raw in ams_unit.get("dry_sf_reason") or []:
        try:
            code = int(raw)
        except (TypeError, ValueError):
            continue
        if code in DRYING_BLOCKING_REASONS:
            codes.append(code)
    if not codes:
        return None
    chosen = next((c for c in codes if c in _POWER_BLOCKER_CODES), None)
    if chosen is None:
        chosen = _RETRACT_BLOCKER_CODE if _RETRACT_BLOCKER_CODE in codes else codes[0]
    return chosen, DRYING_BLOCKING_REASONS[chosen]


def find_ams_unit(raw_data: dict | None, ams_id: int) -> dict | None:
    """Locate an AMS unit dict inside a printer push_status payload by id."""
    if not raw_data:
        return None
    for unit in raw_data.get("ams") or []:
        try:
            if int(unit.get("id", -1)) == ams_id:
                return unit
        except (TypeError, ValueError):
            continue
    return None


async def _record_skipped_as_defective(printer_id: int, skipped: list) -> None:
    """Async coroutine wired into ``on_skipped_objects_changed``: raise the
    running print's defective-part counter to the number of skipped objects.

    A skipped object is a part the operator gave up on, which is what the
    counter means. The value is set to ``max(current, len(skipped))`` rather
    than incremented, for two reasons: the callback carries the whole list (so a
    re-send of the same list must not add anything), and an operator who typed a
    higher number by hand — parts that printed but came out unusable — must not
    have it pulled back down by a later skip.

    Targets the printer's running archive the same way the skip-objects endpoint
    does (newest row at ``status='printing'``). No archive means nothing to
    record: skips only happen mid-print, so this is a lost race, not a state to
    repair.
    """
    if not skipped:
        return

    from backend.app.core.database import async_session
    from backend.app.models.archive import PrintArchive
    from backend.app.services import archive_listing
    from backend.app.services.archive_write_scope import archive_write_scope, load_active_archive_for_write

    try:
        async with async_session() as db:
            # This first lookup discovers an id only. The fresh archive/parts
            # read below happens under its shared archive-facts writer guard.
            # SQLite has to reserve the writer before even that discovery so a
            # completion submission cannot read the same old part totals.
            if db.get_bind().dialect.name == "sqlite" and not db.in_transaction():
                from sqlalchemy import text

                await db.execute(text("BEGIN IMMEDIATE"))
            archive_id = await db.scalar(
                select(PrintArchive.id)
                .where(PrintArchive.printer_id == printer_id)
                .where(PrintArchive.status == "printing")
                .order_by(PrintArchive.id.desc())
                .limit(1)
            )
            if archive_id is None:
                logger.debug("No running archive for printer %s — skipped objects not recorded", printer_id)
                return

            async with archive_write_scope(db, archive_id):
                archive = await load_active_archive_for_write(db, archive_id)
                if archive is None or archive.printer_id != printer_id or archive.status != "printing":
                    logger.debug("Running archive changed before skip write for printer %s", printer_id)
                    return
                if not archive_listing.is_listed(archive):
                    # A calibration print's row is not an archive entry: it carries no defects
                    # (``archive_defects.record_defects`` refuses it the same way).
                    return

                from backend.app.models.archive_part import PrintArchivePart

                rows = (
                    (await db.execute(select(PrintArchivePart).where(PrintArchivePart.archive_id == archive.id)))
                    .scalars()
                    .all()
                )
                id_rows = [r for r in rows if r.identify_ids]
                if id_rows:
                    # Per-part: intersect the (total, not delta) skipped list with
                    # each row's instance ids. max() keeps a hand-raised number.
                    skipped_set = set(skipped)
                    for row in id_rows:
                        hit = len(skipped_set & set(row.identify_ids))
                        if hit > (row.defective or 0):
                            row.defective = hit
                    total = sum(r.defective or 0 for r in rows)
                    new_count = max(archive.defective_count or 0, total)
                else:
                    # Legacy archives without part rows: count-only, as before.
                    new_count = max(archive.defective_count or 0, len(skipped))

                if new_count == archive.defective_count and not id_rows:
                    return

                archive.defective_count = new_count
                await db.commit()
                logger.info(
                    "Archive %s: defective parts raised to %d from %d skipped object(s) on printer %s",
                    archive.id,
                    new_count,
                    len(skipped),
                    printer_id,
                )
    except Exception as e:  # noqa: BLE001 — a counter must never break the MQTT path
        logger.warning("Failed to record skipped objects as defective for printer %s: %s", printer_id, e)


class PrinterInfo:
    """Basic printer info for callbacks."""

    def __init__(self, name: str, serial_number: str):
        self.name = name
        self.serial_number = serial_number


class PrinterManager:
    """Manager for multiple printer connections."""

    def __init__(self):
        self._clients: dict[int, BambuMQTTClient] = {}
        # Server-only, immutable per-print 3MF analysis.  Kept outside MQTT
        # state so reconnecting a client cannot discard a warm table.
        self._print_file_analysis_contexts: dict[int, object] = {}
        self._print_file_analysis_finishing_contexts: dict[tuple[int, int], object] = {}
        self._print_file_analysis_generation = 0
        # Physical run identity is deliberately separate from file-analysis
        # source revisions.  It is server-only and is addressed by execution
        # archive id, never a printable filename.
        self._print_run_bindings: dict[int, object] = {}
        self._print_run_finishing_bindings: dict[tuple[int, int], object] = {}
        self._print_run_binding_sequence = 0
        # A callback is accepted only from the MQTT client generation that is
        # currently registered for this printer. A disconnected paho client
        # can still deliver a queued callback after its replacement exists.
        self._client_generations: dict[int, int] = {}
        # The life of a printer RECORD, apart from its client sessions: odd while
        # its deletion runs, advanced again when that ends, never reset. Work
        # that holds a Printer captures it and proves it before connect, bind
        # and publish, because SQLite gives a deleted printer's id to the next
        # one created (spec gh109-o1 r2 R1).
        self._printer_lives: dict[int, int] = {}
        self._uses_print_file_analysis_service = True
        self._models: dict[int, str | None] = {}  # Cache printer models for feature detection
        self._connected_at: dict[int, float] = {}  # Unix timestamp of last connection
        self._printer_info: dict[int, PrinterInfo] = {}  # Cache printer name/serial for callbacks
        # Record UUIDs, including parked printers observed by a fresh WS grant.
        # Copy-on-write keeps an event's source snapshot immutable across awaits.
        # Ordinary disconnect retains these; deletion clears one before yielding.
        self._record_identities: dict[int, str] = {}
        # The AMS / external-spool reading of a client that has been dropped, so
        # the auto-queue can still tell what a switched-off printer holds
        # (upstream #2876). Kept beside the clients, never inside one: it answers
        # "what did this printer last have loaded", and the AMS merge is
        # additive, so feeding it back into live status would bring an unplugged
        # unit back for good.
        self._last_trays: dict[int, dict] = {}
        self._on_print_start: Callable[[int, dict], None] | None = None
        self._on_print_complete: Callable[[int, dict], None] | None = None
        self._on_print_running_observed: Callable[[int, dict], None] | None = None
        self._on_finish_photo_moment: Callable[[int, dict], None] | None = None
        self._on_status_change: Callable[[int, PrinterState], None] | None = None
        self._on_ams_change: Callable[[int, list], None] | None = None
        self._on_spool_inserted: Callable[[int, dict], None] | None = None
        self._on_layer_change: Callable[[int, int, int, object], None] | None = None
        # #1349: fires when an AMS on the connected printer finishes a
        # drying cycle. Receives ``(printer_id, ams_id)``.
        self._on_drying_complete: Callable[[int, int], None] | None = None
        self._on_drying_cycle_end: Callable[[int, DryingCycleEnd], None] | None = None
        self._on_assignment_verified: Callable[[int, int, int, bool, dict], None] | None = None
        self._on_tray_change: Callable[[int, int, int, object], None] | None = None
        # Usage-journal events beyond tray changes (runout / spool_loaded).
        # Receives ``(printer_id, event, kind, global_tray_id, layer_num)``.
        self._on_usage_event: Callable[[int, str, str | None, int | None, int], None] | None = None
        # The runout tail's journal facts (post-rebuild F-R2). Receives ``(printer_id, event,
        # origin_tray, layer_num, after_gap, subtask_id)``; see ``set_feed_event_callback``.
        self._on_feed_event: Callable[..., None] | None = None
        # A gap in the watch of a running print (G03 §H7); see ``set_observation_gap_callback``.
        self._on_observation_gap: Callable[..., None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        # Track who started the current print (Issue #206)
        self._current_print_user: dict[int, dict] = {}  # {printer_id: {"user_id": int, "username": str}}
        # Plate-clear gate for queue flow, persisted to Printer.awaiting_plate_clear (m010, #961).
        # Semantically INVERTED vs the old _plate_cleared set: presence means the printer is
        # WAITING for user confirmation (blocked from auto-dispatch). Absence means the gate is
        # clear and the scheduler may proceed. Rehydrated from DB at startup so an Auto Off
        # power cycle can't silently bypass a pending confirmation.
        self._awaiting_plate_clear: set[int] = set()
        # A queue job's preheat / heat soak running on the printer (upstream #3839): written only by
        # ``services/preheat`` while its stage runs, shown on the status. None outside the stage.
        self._queue_preheat: dict[int, dict] = {}
        # Macro completion waiters: dispatch pipeline registers an Event here,
        # _broadcast_macro_complete sets it when stg_cur transitions to idle.
        self._macro_waiters: dict[int, tuple[asyncio.Event, dict]] = {}

    def get_printer(self, printer_id: int) -> PrinterInfo | None:
        """Get printer info by ID."""
        return self._printer_info.get(printer_id)

    def printer_id_for_serial(self, serial: str) -> int | None:
        """The printer with this serial number, ignoring case and blanks."""
        wanted = (serial or "").strip().upper()
        if not wanted:
            return None
        for printer_id, info in list(self._printer_info.items()):
            if (info.serial_number or "").strip().upper() == wanted:
                return printer_id
        return None

    def schedule_status_broadcast(self, printer_id: int) -> None:
        """Push this printer's status from any thread — a Panda Breath update (upstream #1466)."""
        if self._loop and self._loop.is_running():
            self._schedule_async(self._broadcast_status_change(printer_id))

    def record_identity_snapshot(self):
        """Server-only immutable publication snapshot; never a wire field."""
        from types import MappingProxyType

        return MappingProxyType(self._record_identities)

    def remember_record_identity(self, printer_id: int, identity: str, *, proven_connection=False) -> None:
        """A fresh admission may seed an unknown parked record, never overwrite
        a source another connection proved. A proven current connect can replace
        the UUID after numeric-PK reuse. No database or network work lives here.
        """
        if self._printer_lives.get(printer_id, 0) % 2 or not isinstance(identity, str) or not identity:
            return
        if printer_id in self._record_identities and not proven_connection:
            return
        self._record_identities = {**self._record_identities, printer_id: identity}

    def current_client_generation(self, printer_id: int) -> int | None:
        """Return the currently accepted MQTT-client generation, if connected."""
        return self._client_generations.get(printer_id)

    def accepts_client_callback_generation(self, printer_id: int, generation: object) -> bool:
        """Whether a queued MQTT callback still belongs to this client session.

        Older integration callers carry no generation and keep their legacy
        recovery path. A callback that *does* name a different live client is
        positively stale and must not reach printer-wide completion effects.
        """
        current = self.current_client_generation(printer_id)
        return not (isinstance(generation, int) and current is not None and generation != current)

    def printer_life(self, printer_id: int) -> int:
        """The record life work captures before its first await (``printer_life_is_current``)."""
        return self._printer_lives.get(printer_id, 0)

    def printer_life_is_current(self, printer_id: int, life: object) -> bool:
        """Whether work that captured ``life`` still belongs to this printer record.

        ``None`` is a caller from before the capture existed and keeps its old
        path. A life captured while a deletion ran is never current: the record
        it belongs to is the one being deleted.
        """
        if life is None:
            return True
        current = self._printer_lives.get(printer_id, 0)
        return life == current and current % 2 == 0

    def begin_printer_deletion(self, printer_id: int) -> int:
        """Retire this record's life and its client session before the delete's first await.

        The client generation is ADVANCED, never removed: with no entry,
        ``accepts_client_callback_generation`` accepts every generation.
        """
        current = self._printer_lives.get(printer_id, 0)
        life = current + 1 if current % 2 == 0 else current + 2
        self._printer_lives[printer_id] = life
        self._record_identities = {
            pid: identity for pid, identity in self._record_identities.items() if pid != printer_id
        }
        self._client_generations[printer_id] = self._client_generations.get(printer_id, 0) + 1
        return life

    def end_printer_deletion(self, printer_id: int, life: int) -> None:
        """Close the deletion that took ``life`` -- committed or not, work captured before it stays retired."""
        if self._printer_lives.get(printer_id) == life:
            self._printer_lives[printer_id] = life + 1

    def life_holds(self, printer_id: int, life: object) -> bool:
        """Whether no deletion of this record began after ``life`` was read.

        The end of a deletion already running when it was read is not a new
        one: a printer created with the reused id right after that commit
        connects, and its session's callbacks run. ``None`` keeps a legacy
        caller's path.
        """
        if not isinstance(life, int):
            return True
        current = self._printer_lives.get(printer_id, 0)
        return current == life or (life % 2 == 1 and current == life + 1)

    def _schedule_for_client(self, printer_id: int, life: int, coro) -> None:
        """Schedule a callback of one client session: it runs only while that session's record lives.

        Checked when the callback starts on the loop, not when the MQTT thread
        queued it -- a deletion in between drops it. An ordinary reconnect
        changes no record life, so the previous session's late callbacks keep
        running as they always did (spec gh109-o1 r2 R7).
        """
        self._schedule_async(self._run_for_client(printer_id, life, coro))

    async def _run_for_client(self, printer_id: int, life: int, coro):
        if not self.life_holds(printer_id, life):
            coro.close()
            return None
        with self.session_scope(printer_id, life):
            return await coro

    @contextmanager
    def session_scope(self, printer_id: int, life: int | None):
        """Run the block as work of the session that captured ``life`` (``session_still_lives`` inside it).

        ``None`` is a caller with no captured life: nothing changes for it.
        """
        if life is None:
            yield
            return
        token = _session_life.set((printer_id, life))
        try:
            yield
        finally:
            _session_life.reset(token)

    def session_still_lives(self, printer_id: int) -> bool:
        """Whether the client session this task runs a callback of still belongs to this printer record.

        True outside any session callback. Asked after an await, before the callback addresses the printer
        again: the id may name the next printer by then.
        """
        held = _session_life.get()
        return held is None or held[0] != printer_id or self.life_holds(printer_id, held[1])

    async def hold_record(self, db, printer_id: int, *, life: int | None = None) -> bool:
        """Lock this printer's row against its deletion, then prove the record still lives.

        SQLite's writer, or the row's ``FOR UPDATE`` on PostgreSQL -- chosen by this session's own connection, as
        the stock claim takes it -- conflicts with the lock the deletion takes before it can commit
        (``lock_sensor_target``), and a deletion changes the record life before its first statement. So a proof
        made under this lock holds until this transaction ends: a deletion begun later waits for it. A check before
        a read proves nothing about the write after it -- read, hold, prove, then write (spec gh109-o1 r2 R6).
        ``life``: what a queued write captured; without it, the running session's. Taken after the reads, with no
        process lock after it, so SQLite's writer is held only for the write.
        """
        from backend.app.core.database import take_write_lock

        await take_write_lock(db, Printer.__table__, printer_id)
        held = (await db.execute(select(Printer.id).where(Printer.id == printer_id).with_for_update())).scalar()
        if held is None:
            return False
        return self.life_holds(printer_id, life) if life is not None else self.session_still_lives(printer_id)

    def update_printer_name(self, printer_id: int, name: str) -> None:
        """Refresh the display name held for callbacks without reconnecting."""
        info = self._printer_info.get(printer_id)
        if info is not None:
            info.name = name

    def set_current_print_user(
        self, printer_id: int, user_id: int, username: str, *, archive_id: int | None = None
    ) -> None:
        """Track a dispatch user's attribution for one execution archive.

        Older callers without an execution archive remain supported for
        external/legacy starts.  A completion handler that *does* know its
        archive must use the guarded readers below: a late A completion may
        never consume B's user attribution merely because both used the same
        printer.
        """
        self._current_print_user[printer_id] = {
            "user_id": user_id,
            "username": username,
            "archive_id": archive_id,
        }

    def get_current_print_user(self, printer_id: int, *, archive_id: int | None = None) -> dict | None:
        """Get the user for this printer, optionally only for one run."""
        user = self._current_print_user.get(printer_id)
        if user is None or archive_id is None:
            return user
        # A legacy record without an address may still belong to this run; it
        # must not, however, be mistaken for a positively addressed new run.
        if user.get("archive_id") not in (None, archive_id):
            return None
        return user

    def clear_current_print_user(self, printer_id: int, *, archive_id: int | None = None) -> bool:
        """Clear user attribution, never clearing another execution archive."""
        user = self._current_print_user.get(printer_id)
        if user is None:
            return False
        if archive_id is not None and user.get("archive_id") not in (None, archive_id):
            return False
        self._current_print_user.pop(printer_id, None)
        return True

    def is_awaiting_plate_clear(self, printer_id: int) -> bool:
        """Returns True when the printer's queue is blocked on user plate-clear confirmation."""
        return printer_id in self._awaiting_plate_clear

    def get_queue_preheat(self, printer_id: int) -> dict | None:
        """The queue job heating this printer before its start, if any (upstream #3839)."""
        return self._queue_preheat.get(printer_id)

    async def publish_queue_preheat(self, printer_id: int, info: dict | None) -> None:
        """Set or clear the preheat stage shown on the printer (upstream #3839).

        BamDude-side like the plate-clear gate, so nothing from the printer carries it to the card, the
        queue row or the Cam Wall: a change is pushed here.
        """
        if info is None:
            if self._queue_preheat.pop(printer_id, None) is None:
                return
        else:
            if self._queue_preheat.get(printer_id) == info:
                return
            self._queue_preheat[printer_id] = dict(info)
        await self._broadcast_status_change(printer_id)

    def set_awaiting_plate_clear(self, printer_id: int, awaiting: bool) -> None:
        """Arm or release the plate-clear gate. Persists to ``Printer.awaiting_plate_clear``
        asynchronously so an Auto Off power cycle can't drop the flag (#961).

        Also broadcasts an updated ``printer_status`` over the WebSocket
        (#1128). ``awaiting_plate_clear`` is a BamDude-side flag — toggling
        it does not produce an MQTT push from the printer, so without an
        explicit broadcast any UI subscriber that's NOT the originating tab
        would stay stale until the next coincidental status refresh. Any
        path that flips the flag (admin script, second tab, automation
        hitting ``POST /printers/{id}/clear-plate`` directly) is covered
        without each call site having to remember to broadcast.
        """
        changed = (printer_id in self._awaiting_plate_clear) != awaiting
        if awaiting:
            self._awaiting_plate_clear.add(printer_id)
        else:
            self._awaiting_plate_clear.discard(printer_id)
        # Guard at the higher layer so we don't create coroutines that
        # ``_schedule_async`` would silently drop (otherwise Python emits
        # "coroutine was never awaited" warnings — visible in sync unit
        # tests that instantiate ``PrinterManager()`` without attaching a
        # loop).
        if self._loop and self._loop.is_running():
            # The record this flag was set for: a queued write never lands on
            # the printer created with its reused id (spec gh109-o1 r2 R5).
            life = self._printer_lives.get(printer_id, 0)
            self._schedule_async(self._persist_awaiting_plate_clear(printer_id, awaiting, publish=changed, life=life))
            self._schedule_async(self._broadcast_status_change(printer_id))
            # WLED (N02, upstream #3124): a gate change produces no MQTT push, so the light is told here, on every call.
            self._tell_wled(printer_id)
            if changed and not awaiting:
                self._schedule_async(self._plate_wait_released(printer_id))

    async def arm_awaiting_plate_clear(self, printer_id: int, archive_id: int) -> str | None:
        """Persist a new plate-clear gate before exposing it to the scheduler.

        Completion used to update memory first and queue a best-effort Boolean
        write.  A restart in that gap lost the hold, and an old card could not
        prove which print it answered.  The database is now authoritative for
        a newly armed gate; legacy callers can keep using the Boolean setter.
        """
        from backend.app.core.database import async_session

        token = secrets.token_urlsafe(24)
        async with async_session() as db:
            printer = await db.get(Printer, printer_id)
            if printer is None:
                return None
            if not self.session_still_lives(printer_id):
                # Asked by a deleted record's session: the row read is the next printer's (gh109-o1 r2 R6).
                return None
            if not printer.require_plate_clear:
                from backend.app.models.archive import PrintArchive
                from backend.app.services.order_auto_eject import archive_mode

                if not archive_mode(await db.get(PrintArchive, archive_id)):
                    return None
            # The reads above awaited: the row may be the next printer's by now (Codex recheck R2-1).
            if not await self.hold_record(db, printer_id):
                return None
            printer.awaiting_plate_clear = True
            printer.awaiting_plate_clear_archive_id = archive_id
            printer.awaiting_plate_clear_token = token
            await db.commit()

        # The commit and the session's close awaited too. Memory gets the gate only for a record that still lives,
        # with no await between this proof and the set: a deletion begun after it takes the gate out with the rest
        # of the id's runtime.
        if not self.session_still_lives(printer_id):
            return None
        # Keep the established in-process/publication path. Its follow-up
        # Boolean write is harmless (the committed row is already True) and
        # preserves callers that observe this manager method in tests/plugins.
        self.set_awaiting_plate_clear(printer_id, True)
        return token

    def confirm_awaiting_plate_clear_released(self, printer_id: int) -> None:
        """Publish an already-committed release without another DB write."""
        changed = printer_id in self._awaiting_plate_clear
        self._awaiting_plate_clear.discard(printer_id)
        if self._loop and self._loop.is_running():
            self._schedule_async(self._broadcast_status_change(printer_id))
            if changed:
                self._schedule_async(self._emit_plate_clear_state(printer_id, False))
                # The plate answer's release never passes through the setter (N02 A11): WLED is told here too.
                self._tell_wled(printer_id)
                self._schedule_async(self._plate_wait_released(printer_id))

    async def _plate_wait_released(self, printer_id: int) -> None:
        """A released plate-clear gate closes the printer's plate wait now («Extended maintenance»,
        ``downtime_triggers.plate_released``), not on the scheduler's next pass."""
        from backend.app.services import downtime_triggers

        await downtime_triggers.plate_released(printer_id)

    def _tell_wled(self, printer_id: int) -> None:
        """Give WLED the printer's current state after a plate-gate change (N02). Never fails the caller."""
        state = self.get_status(printer_id)
        if not state:
            return
        try:
            from backend.app.services.wled import wled_manager

            wled_manager.handle_status(printer_id, state, awaiting_plate_clear=self.is_awaiting_plate_clear(printer_id))
        except Exception:  # noqa: BLE001
            logger.debug("WLED plate-gate update failed for printer %s", printer_id, exc_info=True)

    async def _emit_plate_clear_state(self, printer_id: int, awaiting: bool) -> None:
        info = self.get_printer(printer_id)
        if info is None:
            return
        from backend.app.services.mqtt_relay import mqtt_relay

        await mqtt_relay.on_plate_clear_state(printer_id, info.name, info.serial_number, awaiting)

    async def _broadcast_status_change(self, printer_id: int) -> None:
        """Emit a ``printer_status`` WebSocket update for this printer (#1128).

        Used for state changes that don't come from MQTT, including plate
        clearance, HMS muting and MQTT recording. BamDude-side flags added
        to ``printer_state_to_dict`` should plumb through here too.
        The existing MQTT-driven broadcast in ``main.on_printer_status_change``
        deduplicates on a status_key that intentionally excludes BamDude
        flags, so flags need their own emit. Lazy-imports ``ws_manager`` to
        keep this module clean of application-layer infra at import time.
        """
        state = self.get_status(printer_id)
        if not state:
            # Printer disconnected — nothing to broadcast. The next reconnect
            # produces a fresh status push anyway.
            return
        try:
            from backend.app.core.websocket import ws_manager
            from backend.app.services.plate_hold import repeat_available

            await ws_manager.send_printer_status(
                printer_id,
                printer_state_to_dict(
                    state,
                    printer_id,
                    self.get_model(printer_id),
                    self.get_drying_targets(printer_id),
                    repeat_available=await repeat_available(printer_id),
                ),
            )
        except Exception as e:
            logger.warning(
                "Failed to broadcast printer_status after BamDude-side state change for printer %d: %s",
                printer_id,
                e,
            )

    async def _persist_awaiting_plate_clear(
        self, printer_id: int, awaiting: bool, publish: bool = False, life: int | None = None
    ) -> None:
        """Best-effort DB write for the awaiting-plate-clear flag. Swallows errors
        (connection issues shouldn't break the in-memory scheduler gate)."""
        try:
            from backend.app.core.database import async_session

            async with async_session() as db:
                result = await db.execute(select(Printer).where(Printer.id == printer_id))
                printer = result.scalar_one_or_none()
                if printer is not None and not self.life_holds(printer_id, life):
                    return  # the row is the next record's, created with the deleted one's id
                if printer and printer.awaiting_plate_clear != awaiting:
                    # Proved again under the record's hold: the read awaited (spec gh109-o1 r2 R5/R6).
                    if not await self.hold_record(db, printer_id, life=life):
                        return
                    printer.awaiting_plate_clear = awaiting
                    if not awaiting:
                        printer.awaiting_plate_clear_archive_id = None
                        printer.awaiting_plate_clear_token = None
                    await db.commit()
            # The relay names the printer by its current name and serial: never the next record's.
            if publish and printer is not None and self.life_holds(printer_id, life):
                await self._emit_plate_clear_state(printer_id, awaiting)
        except Exception as e:  # pragma: no cover — persistence is best-effort
            logger.warning("Failed to persist awaiting_plate_clear for printer %s: %s", printer_id, e)

    # ── Hidden HMS entries (services/hms_mute) ───────────────────────────────

    def apply_hms_mute(self, printer_id: int, full_code: str) -> bool:
        """Hide a stack entry on the live client now; the route has already
        persisted it. True when a connected client took it (a disconnected
        printer picks the mute up from the DB on its next connect)."""
        client = self._clients.get(printer_id)
        taken = bool(client and client.mute_hms(full_code))
        if self._loop and self._loop.is_running():
            self._schedule_async(self._broadcast_status_change(printer_id))
        return taken

    def apply_hms_unmute(self, printer_id: int, full_code: str) -> bool:
        client = self._clients.get(printer_id)
        taken = bool(client and client.unmute_hms(full_code))
        if self._loop and self._loop.is_running():
            self._schedule_async(self._broadcast_status_change(printer_id))
        return taken

    async def _forget_hms_mutes(self, printer_id: int, gone: set[str]) -> None:
        """The printer dropped the entries: drop their rows, and tell the UI."""
        try:
            from backend.app.core.database import async_session
            from backend.app.services.hms_mute import forget

            async with async_session() as db:
                await forget(db, printer_id, set(gone))
                await db.commit()
        except Exception as e:  # noqa: BLE001 — best-effort bookkeeping
            logger.warning("Failed to forget hidden HMS entries for printer %s: %s", printer_id, e)
        await self._broadcast_status_change(printer_id)

    async def load_awaiting_plate_clear_from_db(self) -> None:
        """Rehydrate the in-memory set from Printer.awaiting_plate_clear at startup (#961)."""
        from backend.app.core.database import async_session

        async with async_session() as db:
            result = await db.execute(select(Printer.id).where(Printer.awaiting_plate_clear.is_(True)))
            ids = [row[0] for row in result.all()]
        self._awaiting_plate_clear = set(ids)
        from backend.app.services.mqtt_relay import mqtt_relay

        mqtt_relay.publish_plate_clear_snapshot()
        if ids:
            logger.info("Restored awaiting_plate_clear gate for %d printer(s): %s", len(ids), ids)

    def set_event_loop(self, loop: asyncio.AbstractEventLoop):
        """Set the event loop for async callbacks."""
        self._loop = loop

    def set_print_start_callback(self, callback: Callable[[int, dict], None]):
        """Set callback for print start events."""
        self._on_print_start = callback

    def set_print_complete_callback(self, callback: Callable[[int, dict], None]):
        """Set callback for print completion events."""
        self._on_print_complete = callback

    def set_print_running_observed_callback(self, callback: Callable[[int, dict], None]):
        """Set callback for restart-recovery RUNNING-state observations (#1485
        follow-up). Fires the first time we see ``state == RUNNING`` for a
        printer that started its print before BamDude came up — the #1304
        guard suppresses ``on_print_start`` for these, so anything that
        normally hangs off it (e.g. timelapse baseline capture) needs this
        hook to recover."""
        self._on_print_running_observed = callback

    def set_finish_photo_moment_callback(self, callback: Callable[[int, dict], None]):
        """Set callback for the #1721 finish-photo moment.

        Fires on the stage-22 ("Filament unloading") edge at end-of-print
        — the framing window where the toolhead is parked but the bed
        hasn't dropped yet. Falls back to firing at the FINISH-state
        transition for prints that skip stage 22 (cancel, external-spool-
        only, HMS halt, firmware variants). Payload includes the
        ``trigger`` key (``"stage_22"`` or ``"finish_state"``) and
        ``timelapse_was_active`` so the photo path can choose between
        live-camera capture and timelapse last-frame extraction."""
        self._on_finish_photo_moment = callback

    def set_status_change_callback(self, callback: Callable[[int, PrinterState], None]):
        """Set callback for status change events."""
        self._on_status_change = callback

    def set_ams_change_callback(self, callback: Callable[[int, list], None]):
        """Set callback for AMS data change events."""
        self._on_ams_change = callback

    def set_spool_inserted_callback(self, callback: Callable[[int, dict], None]):
        self._on_spool_inserted = callback

    def set_layer_change_callback(self, callback: Callable[[int, int, int, object], None]):
        """Set callback for layer change events.

        Receives ``(printer_id, layer_num, previous_layer)``.
        """
        self._on_layer_change = callback

    def set_drying_complete_callback(self, callback: Callable[[int, int], None]):
        """Set callback for AMS drying completion events (#1349).

        Receives ``(printer_id, ams_id)``. Fires once per falling edge of
        ``dry_time`` (>0 → 0) for each AMS unit on the connected printer.
        """
        self._on_drying_complete = callback

    def set_drying_cycle_end_callback(self, callback: Callable[[int, DryingCycleEnd], None]):
        """Set callback for the end of an AMS drying cycle (upstream 84f320b85).

        Receives ``(printer_id, DryingCycleEnd)`` when a unit's countdown falls
        to 0, with what was seen of the cycle.
        """
        self._on_drying_cycle_end = callback

    def set_assignment_verified_callback(self, callback: Callable[[int, int, int, bool, dict], None]):
        """Set callback for spool-assignment read-back verification (upstream #2582).

        Receives ``(printer_id, ams_id, tray_id, verified, detail)``. Fires once
        per assignment either when the tray telemetry confirms the pushed
        filament id or when the verification window elapses without it.
        """
        self._on_assignment_verified = callback

    def set_tray_change_callback(self, callback: Callable[[int, int, int, object], None]):
        """Set callback for mid-print tray changes.

        Receives ``(printer_id, global_tray_id, layer_num)`` for every entry
        appended to the printer's tray-change log, so it can be persisted for
        the completion-time weight split.
        """
        self._on_tray_change = callback

    def set_usage_event_callback(self, callback: Callable[[int, str, str | None, int | None, int], None]):
        """Set callback for usage-journal events beyond tray changes.

        Receives ``(printer_id, event, kind, global_tray_id, layer_num)`` —
        ``event`` is ``"runout"`` (kind pause/autoswitch/external/ambiguous)
        or ``"spool_loaded"`` (replacement detected after a runout). main.py
        mirrors these into the ``print_usage_events`` journal.
        """
        self._on_usage_event = callback

    def set_feed_event_callback(self, callback: Callable[..., None]):
        """Set callback for the runout tail's journal facts (post-rebuild F-R2).

        Receives ``(printer_id, event, origin_tray, layer_num, after_gap, subtask_id, generation)``
        — ``event`` is ``"tail_start"`` or ``"feed_return"``; ``subtask_id`` and the client's
        journal ``generation`` are the print the client was on when it observed the fact, so a
        late fact never lands in the next print. Scheduled in arrival order with the
        tray-change and usage callbacks.
        """
        self._on_feed_event = callback

    def set_observation_gap_callback(self, callback: Callable[..., None]):
        """Set callback for a gap in the watch of a running print (G03 §H7).

        Receives ``(printer_id, generation, subtask_id, layer_num)`` — the client's journal
        ``generation`` and ``subtask_id`` when the gap was noted (a new client, a reconnect),
        and the first layer seen again. Scheduled in arrival order with the tray-change and
        usage callbacks, ahead of the facts of the frame that reported it.
        """
        self._on_observation_gap = callback

    def _schedule_async(self, coro):
        """Schedule an async coroutine from a sync context.

        Captures exceptions from the coroutine and logs them to prevent
        silent failures in callbacks.
        """
        if self._loop and self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)

            def handle_exception(f):
                try:
                    # This will re-raise any exception from the coroutine
                    f.result()
                except (concurrent.futures.CancelledError, asyncio.CancelledError):
                    # Loop is shutting down — coroutines get cancelled by design.
                    # Silently swallow so we don't pollute the shutdown log.
                    pass
                except Exception as e:
                    import logging

                    logging.getLogger(__name__).error(f"Exception in scheduled callback: {e}", exc_info=True)

            future.add_done_callback(handle_exception)

    async def connect_printer(self, printer: Printer, *, life: int | None = None) -> bool:
        """Connect to a printer.

        ``life`` is the record life a caller holding its ``Printer`` captured
        when its own work began (dispatch, the scheduler's power-on wait): a
        Printer of a deleted record never reconnects, and never replaces the
        client of the printer created with the reused id. Every connect also
        abandons its client when a deletion begins during its own await.
        """
        if not self.printer_life_is_current(printer.id, life):
            logger.warning("Not connecting printer %s: the caller's Printer belongs to a deleted record", printer.id)
            return False
        session_life = self._printer_lives.get(printer.id, 0)
        # Capture the outgoing client (if any) before tearing it down — its
        # print-lifecycle flags are carried onto the replacement so a print
        # that finished during a stale window is still recognised as
        # complete. See BambuMQTTClient.carry_print_lifecycle_from.
        prior_client = self._clients.get(printer.id)
        if printer.id in self._clients:
            self.disconnect_printer(printer.id)

        printer_id = printer.id
        printer_serial = printer.serial_number
        client_generation = self._client_generations.get(printer_id, 0) + 1
        self._client_generations[printer_id] = client_generation

        def _with_life(data: dict) -> dict:
            # The record life this session was registered under, so a receiver
            # can prove it again after its own awaits (spec gh109-o1 r2 R6).
            return {**data, "_bamdude_printer_life": session_life}

        def on_state_change(state: PrinterState):
            if self._on_status_change:
                self._schedule_for_client(printer_id, session_life, self._on_status_change(printer_id, state))

        def on_print_start(data: dict):
            if self._on_print_start:
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_print_start(
                        printer_id, {**_with_life(data), "_bamdude_client_generation": client_generation}
                    ),
                )

        def on_print_complete(data: dict):
            if self._on_print_complete:
                # Copy before scheduling: the MQTT client mutates its live
                # state immediately after terminal detection. The generation
                # belongs to this callback source, not to mutable print state.
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_print_complete(
                        printer_id,
                        {**_with_life(data), "_bamdude_client_generation": client_generation},
                    ),
                )

        def on_print_running_observed(data: dict):
            if self._on_print_running_observed:
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_print_running_observed(
                        printer_id, {**_with_life(data), "_bamdude_client_generation": client_generation}
                    ),
                )

        def on_finish_photo_moment(data: dict):
            if self._on_finish_photo_moment:
                self._schedule_for_client(
                    printer_id, session_life, self._on_finish_photo_moment(printer_id, _with_life(data))
                )

        def on_ams_change(ams_data: list):
            if self._on_ams_change:
                self._schedule_for_client(printer_id, session_life, self._on_ams_change(printer_id, ams_data))

        def on_spool_inserted(event: dict):
            if self._on_spool_inserted:
                self._schedule_for_client(printer_id, session_life, self._on_spool_inserted(printer_id, event))

        def on_setting_accepted(ams_id: int, tray_id: int):
            # The slot's weight follows its accepted filament setting (G03 §W4): the one sender.
            from backend.app.services import slot_filament_weight

            self._schedule_for_client(
                printer_id, session_life, slot_filament_weight.setting_accepted(printer_id, ams_id, tray_id)
            )

        def on_layer_change(layer_num: int, previous_layer: int):
            if self._on_layer_change:
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_layer_change(printer_id, layer_num, previous_layer, client._layer_frame_observation),
                )

        def on_drying_complete(ams_id: int):
            if self._on_drying_complete:
                self._schedule_for_client(printer_id, session_life, self._on_drying_complete(printer_id, ams_id))

        def on_drying_cycle_end(cycle: DryingCycleEnd):
            if self._on_drying_cycle_end:
                self._schedule_for_client(printer_id, session_life, self._on_drying_cycle_end(printer_id, cycle))

        def on_assignment_verified(ams_id: int, tray_id: int, verified: bool, detail: dict):
            if self._on_assignment_verified:
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_assignment_verified(printer_id, ams_id, tray_id, verified, detail),
                )

        def on_tray_change(tray_global: int, layer_num: int):
            if self._on_tray_change:
                self._schedule_for_client(
                    printer_id, session_life, self._on_tray_change(printer_id, tray_global, layer_num)
                )

        def on_usage_event(event: str, kind: str | None, tray_global: int | None, layer_num: int):
            if self._on_usage_event:
                self._schedule_for_client(
                    printer_id, session_life, self._on_usage_event(printer_id, event, kind, tray_global, layer_num)
                )

        def on_feed_event(event: str, origin: int, layer_num: int, after_gap: bool):
            if self._on_feed_event:
                # Read on the MQTT thread inside the observation: the print it was made in.
                subtask_id = getattr(getattr(client, "state", None), "subtask_id", None)
                generation = client.journal_generation()
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_feed_event(printer_id, event, origin, layer_num, after_gap, subtask_id, generation),
                )

        def on_observation_gap(generation: int, subtask_id: str | None, layer_num: int):
            if self._on_observation_gap:
                self._schedule_for_client(
                    printer_id,
                    session_life,
                    self._on_observation_gap(printer_id, generation, subtask_id, layer_num),
                )

        def on_macro_complete(macro_name: str, status: str):
            self._schedule_for_client(
                printer_id, session_life, self._broadcast_macro_complete(printer_id, macro_name, status)
            )

        def on_kprofiles_changed():
            # Hash-diff in the MQTT client already filtered out duplicate
            # broadcasts, so this fires exactly when the printer's profile
            # list actually changed (connect / set / edit / delete / save).
            self._schedule_for_client(printer_id, session_life, _sync_kprofiles_for_printer(printer_id))

        def on_kprofile_tables_due(diameters: list[str]):
            self._schedule_for_client(printer_id, session_life, _prime_kprofile_tables(printer_id, diameters))

        def on_skipped_objects_changed(skipped: list):
            self._schedule_for_client(printer_id, session_life, _record_skipped_as_defective(printer_id, skipped))

        def on_lights_report(on: bool):
            # A switch of the chamber light, from anywhere. The camera-light
            # lease decides whether it was ours (services/camera_light).
            from backend.app.services import camera_light

            self._schedule_for_client(printer_id, session_life, camera_light.note_light_report(printer_id, on))

        def on_request_topic_verdict(firmware: str | None):
            self._schedule_for_client(
                printer_id, session_life, _store_request_topic_verdict(printer_id, printer_serial, firmware)
            )

        def on_module_report(report):
            # The answer to our own ``get_version`` in this connection: the accessories with a
            # serial follow it (spec equipment-wear §2), as work of this session's record.
            from backend.app.services import accessory_reports

            self._schedule_for_client(
                printer_id, session_life, accessory_reports.on_report(printer_id, report, session_life)
            )

        def on_first_status(live_state: str, live_file: str, live_subtask_id: str = "", live_subtask_name: str = ""):
            # First full status after each fresh connect — run the reconcile
            # sweep so a print that finished while BamDude was stopped or
            # disconnected (or a ghost-replay under a new subtask) gets its
            # archive closed and queue advanced.
            from backend.app.services.print_reconciliation import reconcile_printer_prints

            self._schedule_for_client(
                printer_id,
                session_life,
                reconcile_printer_prints(
                    printer_id,
                    live_state,
                    live_file,
                    live_subtask_id,
                    live_subtask_name,
                    printer_life=session_life,
                ),
            )

        client = BambuMQTTClient(
            ip_address=printer.ip_address,
            serial_number=printer.serial_number,
            access_code=printer.access_code,
            model=printer.model,
            on_state_change=on_state_change,
            on_print_start=on_print_start,
            on_print_complete=on_print_complete,
            on_ams_change=on_ams_change,
            on_spool_inserted=on_spool_inserted,
            on_layer_change=on_layer_change,
            on_macro_complete=on_macro_complete,
            on_kprofiles_changed=on_kprofiles_changed,
            on_first_status=on_first_status,
            on_drying_complete=on_drying_complete,
            on_drying_cycle_end=on_drying_cycle_end,
            on_print_running_observed=on_print_running_observed,
            on_finish_photo_moment=on_finish_photo_moment,
            on_assignment_verified=on_assignment_verified,
            on_skipped_objects_changed=on_skipped_objects_changed,
            on_lights_report=on_lights_report,
            on_tray_change=on_tray_change,
            on_usage_event=on_usage_event,
            on_feed_event=on_feed_event,
            on_observation_gap=on_observation_gap,
            on_kprofile_tables_due=on_kprofile_tables_due,
            request_topic_refused_firmware=getattr(printer, "request_topic_refused_firmware", None),
            on_request_topic_verdict=on_request_topic_verdict,
            on_setting_accepted=on_setting_accepted,
            on_module_report=on_module_report,
        )

        # Carry print-tracking state across the client recreation so a
        # mid-print stale reconnect doesn't lose completion detection.
        if prior_client is not None:
            client.carry_print_lifecycle_from(prior_client)

        # Stack entries the operator chose to hide (services/hms_mute), loaded
        # before the first push so a hidden entry never flashes on the card.
        # Best-effort: a DB hiccup here costs a flash, never the connection.
        try:
            from backend.app.core.database import async_session as _hms_session
            from backend.app.services.hms_mute import load_muted_codes

            async with _hms_session() as _db:
                client.set_muted_hms_codes(await load_muted_codes(_db, printer_id))
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not load hidden HMS entries for printer %s: %s", printer_id, e)
        if not self.life_holds(printer_id, session_life):
            # Deleted while this connect awaited: nothing is registered for a
            # record that is gone (spec gh109-o1 r2 R1).
            logger.warning("Not registering a client for printer %s: it was deleted during the connect", printer_id)
            return False
        # The life the session's callbacks are proved against: the end of a
        # deletion that was already running when this connect began is not a
        # new deletion, so the record created with the reused id gets its own.
        session_life = self._printer_lives.get(printer_id, 0)
        client.on_hms_mute_expired = lambda gone, pid=printer_id: self._schedule_for_client(
            pid, session_life, self._forget_hms_mutes(pid, gone)
        )

        client.connect()
        self._clients[printer_id] = client
        self._connected_at[printer_id] = time.time()
        self._models[printer_id] = printer.model  # Cache model for feature detection
        self._printer_info[printer_id] = PrinterInfo(printer.name, printer.serial_number)
        self.remember_record_identity(printer_id, printer.connector_identity, proven_connection=True)

        # Active poll until paho's `_on_connect` flips `state.connected`, capped
        # at 10s. Replaces the prior fixed `await asyncio.sleep(1)` which raced
        # against parallel reconnects during bulk dispatch (4+ printers running
        # `ensure_fresh_connection_for_printer` simultaneously made some TLS
        # handshakes miss the 1-second budget and the dispatcher would error
        # out with "Can`t re-connect printer MQTT" even though the connection
        # arrived a moment later). Healthy network: returns within ~100-300 ms
        # like before. Fully offline: still returns False, just after 10s
        # instead of 1s — the slower failure path is the trade-off for not
        # spuriously failing on a busy moment.
        for _ in range(max(1, round(CONNECT_CONFIRM_SECONDS / _CONNECT_CONFIRM_POLL_SECONDS))):  # 100 × 100 ms = 10 s
            if client.state.connected:
                break
            await asyncio.sleep(_CONNECT_CONFIRM_POLL_SECONDS)

        # Trigger a one-shot 3MF download retry for any fallback archives
        # on this printer — now that we're back online, the file may be
        # reachable.
        if client.state.connected:
            try:
                from backend.app.services.archive_download_retry import archive_download_retry

                spawn_background_task(
                    archive_download_retry.retry_printer_archives(printer_id),
                    name=f"retry-printer-archives-{printer_id}",
                )
            except Exception as e:
                logger.debug("Failed to schedule 3MF retry on printer %s connect: %s", printer_id, e)

        return client.state.connected

    @staticmethod
    def _tray_keys(raw: dict | None) -> dict:
        raw = raw or {}
        return {key: raw[key] for key in ("ams", "vt_tray") if isinstance(raw.get(key), list)}

    def last_tray_reading(self, printer_id: int) -> dict:
        """What this printer last reported loaded: ``{"ams": [...], "vt_tray": [...]}``.

        History, not status — for a printer that is off. The live client's own
        reading first (it keeps ``raw_data`` after the printer goes offline),
        else the one left behind when a client was dropped. ``{}`` means never
        heard in this process, which is not the same as nothing loaded.
        """
        client = self._clients.get(printer_id)
        live = self._tray_keys(client.state.raw_data) if client is not None else {}
        return live or self._last_trays.get(printer_id, {})

    def disconnect_printer(self, printer_id: int, timeout: float = 0):
        """Disconnect from a printer."""
        if printer_id in self._clients:
            trays = self._tray_keys(self._clients[printer_id].state.raw_data)
            # A record being deleted leaves no tray history for the printer its id names next.
            if trays and self._printer_lives.get(printer_id, 0) % 2 == 0:
                self._last_trays[printer_id] = trays
            self._clients[printer_id].disconnect(timeout=timeout)
            del self._clients[printer_id]
        self._connected_at.pop(printer_id, None)  # Clean up connection timestamp
        # No connection, no current module report: its serials contest nothing (spec equipment-wear §2).
        from backend.app.services import accessory_reports

        accessory_reports.forget(printer_id)
        self._models.pop(printer_id, None)  # Clean up model cache
        self._printer_info.pop(printer_id, None)  # Clean up printer info cache

    def disconnect_all(self, timeout: float = 0):
        """Disconnect from all printers."""
        for printer_id in list(self._clients.keys()):
            self.disconnect_printer(printer_id, timeout=timeout)

    def get_status(self, printer_id: int) -> PrinterState | None:
        """Get the current status of a printer (checks for stale connections)."""
        if not self.session_still_lives(printer_id):
            return None
        if printer_id in self._clients:
            client = self._clients[printer_id]
            # Check staleness and update connected state if needed
            client.check_staleness()
            return client.state
        return None

    def peek_status(self, printer_id: int) -> tuple[PrinterState | None, float | None, bool]:
        """Read-only telemetry for monitoring: never run reconnect side effects."""
        client = self._clients.get(printer_id)
        if client is None:
            return None, None, False
        return client.state, client.status_received_at, client.is_stale()

    def power_cut_by_bamdude(self, printer_id: int) -> bool:
        """BamDude switched this printer's mains plug off and has not heard the printer since."""
        client = self._clients.get(printer_id)
        return client is not None and client.power_cut_by_bamdude is True

    # Gcode states in which a job is loaded / in progress and cutting power
    # would ruin the print. PAUSE is included on purpose — a paused print is
    # still loaded on the bed. Used by the smart-plug auto-off guard (#1890) so
    # a re-print started from the touchscreen isn't killed mid-print.
    ACTIVE_PRINT_STATES = ("RUNNING", "PAUSE", "PREPARE", "SLICING")

    def is_print_active(self, printer_id: int) -> bool:
        """True when the printer currently has a print loaded / in progress.

        Returns False when disconnected or in any idle/terminal state
        (IDLE / FINISH / FAILED / unknown), so callers fail *open* only for
        the safe "nothing is printing" case. #1890.
        """
        state = self.get_status(printer_id)
        if not state or not state.connected:
            return False
        return state.state in self.ACTIVE_PRINT_STATES

    def get_model(self, printer_id: int) -> str | None:
        """Get the cached model for a printer."""
        return self._models.get(printer_id)

    def tray_layout(self, printer_id: int | None, model: str | None = None) -> TrayLayout:
        """How a printer numbers its trays (``utils/tray_ids``): its live units, rack and model.

        With no live client the model's config still says whether it is a
        direct-connected rack, so a stored slot keeps its meaning offline.
        """
        client = self._clients.get(printer_id) if printer_id is not None else None
        if client is not None:
            return client.tray_layout()
        return TrayLayout.build(None, model=model or (self._models.get(printer_id) if printer_id is not None else None))

    def rack_state(self, printer_id: int | None):
        """A direct rack's hotends and holder (``utils/direct_rack``); ``NO_RACK`` without a live client or rack."""
        from backend.app.utils.direct_rack import NO_RACK

        client = self._clients.get(printer_id) if printer_id is not None else None
        return client.rack_state() if client is not None else NO_RACK

    def effective_model_for(self, printer_id: int, model: str | None = None) -> str | None:
        """Model for file compatibility; physical model stays in the printer row.

        Reads the state through ``peek_status`` — a read, never ``get_status``'s
        staleness check, whose side effects the monitor and the forecast must not
        trigger (the TV snapshot reaches this through the farm forecast).
        """
        state, _received_at, _stale = self.peek_status(printer_id)
        return effective_model_for_state(model or self.get_model(printer_id), state)

    def get_drying_targets(self, printer_id: int) -> dict[int, dict] | None:
        """Get cached active drying target params keyed by AMS id.

        Returned shape: ``{ams_id: {"filament": str, "temp": int}}``. Returns
        ``None`` when the printer is not connected. Seeded by
        ``send_drying_command(mode=1)`` and cleared when drying stops.
        """
        client = self._clients.get(printer_id)
        return client._drying_targets if client else None

    def get_all_statuses(self) -> dict[int, PrinterState]:
        """Get status of all connected printers (checks for stale connections)."""
        result = {}
        for printer_id, client in self._clients.items():
            # Check staleness and update connected state if needed
            client.check_staleness()
            result[printer_id] = client.state
        return result

    def is_connected(self, printer_id: int) -> bool:
        """Check if a printer is connected (checks for stale connections)."""
        if printer_id in self._clients:
            client = self._clients[printer_id]
            # Check staleness and update connected state if needed
            return client.check_staleness()
        return False

    def get_client(self, printer_id: int) -> BambuMQTTClient | None:
        """Get the MQTT client for a printer -- never to a callback of a deleted record's session."""
        if not self.session_still_lives(printer_id):
            return None
        return self._clients.get(printer_id)

    async def ensure_fresh_connection(self, printer_id: int) -> bool:
        """Reconnect if MQTT connection exceeded the printer's mqtt_connection_timeout.

        Fetches the Printer from DB. Use ensure_fresh_connection_for_printer() if you already have it.
        Returns True if connection is fresh (or was refreshed), False if reconnect failed.
        """
        from backend.app.core.database import async_session

        async with async_session() as db:
            result = await db.execute(select(Printer).where(Printer.id == printer_id))
            printer = result.scalar_one_or_none()

        if not printer:
            return False

        return await self.ensure_fresh_connection_for_printer(printer)

    async def ensure_fresh_connection_for_printer(self, printer: Printer, *, life: int | None = None) -> bool:
        """Reconnect if MQTT connection exceeded the printer's mqtt_connection_timeout.

        Use this when you already have the Printer ORM object to avoid an extra DB query.
        Returns True if connection is fresh (or was refreshed), False if reconnect failed.
        ``life`` is what the caller captured when its work began: a deleted
        record's work is told its connection is gone (``connect_printer``).
        """
        printer_id = printer.id
        if not self.printer_life_is_current(printer_id, life):
            return False
        connected_at = self._connected_at.get(printer_id)
        if not connected_at:
            return printer_id in self._clients

        timeout = getattr(printer, "mqtt_connection_timeout", 0)
        if timeout <= 0:
            return True  # Timeout disabled

        elapsed = time.time() - connected_at
        if elapsed <= timeout:
            return True  # Connection still fresh

        logger.info(
            "MQTT connection stale for printer %s (%.0fs > %ds), reconnecting...",
            printer.name,
            elapsed,
            timeout,
        )
        ok = await self.connect_printer(printer, life=life)
        if not ok:
            # Background dispatch and most callers raise a generic "Can`t
            # re-connect printer MQTT" without printer context — surface
            # the printer name + IP here so the operator can match the
            # failure to a specific machine in the logs.
            logger.warning(
                "MQTT reconnect failed for printer %s (id=%s, ip=%s) after the connect-timeout poll",
                printer.name,
                printer.id,
                printer.ip_address,
            )
        return ok

    def mark_printer_offline(self, printer_id: int):
        """Mark a printer as offline and trigger status callback.

        This is used when we know the printer power was cut (e.g., smart plug turned off)
        to immediately update the UI without waiting for MQTT timeout.
        """
        import logging

        logger = logging.getLogger(__name__)

        if printer_id in self._clients:
            client = self._clients[printer_id]
            if client.state.connected:
                logger.info("Marking printer %s as offline (smart plug power off)", printer_id)
                # Out of sight because the power went, until the printer is heard
                # again. Only a printer in sight: one a Wi-Fi drop already hid
                # may not be fed by this plug at all (an accessory left marked
                # as the printer's), and the drying wait then keeps the power.
                # Noted first: a frame on paho's thread before the next line
                # then finds the grace running and no gap yet to close.
                client.note_power_cut_by_bamdude()
                # A drying cycle under the plug ends with the power, not at its
                # time: the first report after it must not read as finished (#3662).
                client.note_power_off()
                client.state.connected = False
                client.state.state = "unknown"
                # Trigger the status change callback to broadcast via WebSocket
                if self._on_status_change:
                    self._schedule_async(self._on_status_change(printer_id, client.state))

    def get_feed_snapshot(self, printer_id: int):
        from backend.app.services.printer_feed_snapshot import PrinterFeedSnapshot

        client = self._clients.get(printer_id)
        if client:
            return client.get_feed_snapshot(printer_id)
        return PrinterFeedSnapshot(printer_id, self._models.get(printer_id), False, 0, "", False, False, False, ())

    def start_print(
        self,
        printer_id: int,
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
        printer_life: int | None = None,
        calibration: bool = False,
        project_slots: int | None = None,
    ) -> bool:
        """Start a print on a connected printer.

        ``printer_life`` is the record life the caller captured when its work
        began: work of a deleted record never publishes to the printer created
        with the reused id (spec gh109-o1 r2 R1).

        ``storage`` says which medium the file was uploaded to and therefore
        which URL scheme the command carries; ``file_md5`` is the digest of the
        uploaded bytes, used only on the internal path. ``timelapse_storage``
        is a different question about a different medium — where the RECORDING
        goes — and the two are independent.

        ``nozzle_mapping`` is an opaque JSON string captured from BambuStudio's
        project_file MQTT command (H2C rack-swap slicer pick preservation,
        #1780). It rides through to the MQTT client untouched; the dispatch
        builder there parses + injects it only on dual-nozzle models.
        """
        caller = traceback.extract_stack(limit=3)[0]
        logger.info(
            "PRINT COMMAND: printer=%s, file=%s, caller=%s:%s:%s",
            printer_id,
            filename,
            caller.filename.split("/")[-1],
            caller.lineno,
            caller.name,
        )
        if not self.printer_life_is_current(printer_id, printer_life):
            logger.warning("Start refused on printer %s: the work belongs to a deleted printer record", printer_id)
            return False
        if printer_id in self._clients:
            return self._clients[printer_id].start_print(
                filename,
                plate_id,
                ams_mapping=ams_mapping,
                timelapse=timelapse,
                bed_levelling=bed_levelling,
                flow_cali=flow_cali,
                layer_inspect=layer_inspect,
                use_ams=use_ams,
                nozzle_offset_cali=nozzle_offset_cali,
                nozzle_mapping=nozzle_mapping,
                nozzle_slot_extruders=nozzle_slot_extruders,
                storage=storage,
                file_md5=file_md5,
                timelapse_storage=timelapse_storage,
                **({"submission_id": submission_id} if submission_id is not None else {}),
                **({"routing_guard": routing_guard} if routing_guard is not None else {}),
                **({"calibration": True} if calibration else {}),
                **({"project_slots": project_slots} if project_slots is not None else {}),
            )
        return False

    def start_refusal_reason(self, printer_id: int) -> str:
        """Why the last ``start_print`` for this printer published nothing — a routing refusal code.

        Read right after a False from ``start_print``: the MQTT client records the refusal
        where it decides it (busy, not connected). A printer with no client was never
        connected; a refusal nobody recorded is the generic ``start_refused``.
        """
        client = self._clients.get(printer_id)
        if client is None:
            return "printer_not_connected"
        reason = getattr(client, "last_start_refusal", None)
        return reason if isinstance(reason, str) and reason else "start_refused"

    async def execute_macro_and_wait(
        self,
        printer_id: int,
        gcode: str,
        macro_name: str,
        *,
        may_run: Callable[[], bool] | None = None,
        on_send: Callable[[], Awaitable[None]] | None = None,
    ) -> tuple[bool, str]:
        """Send a macro and block until ``on_macro_complete`` fires or the printer disconnects.

        ``on_send`` is awaited once, right before the command goes out -- after the connection and ``may_run``
        let it -- for what a sent macro means whatever its answer (a swap's ``change_table`` spends a plate).

        Uses :func:`macro_executor.send_macro_and_await_ack` for the initial
        send+ACK, then waits for the ``stg_cur`` idle transition (reported by
        ``_broadcast_macro_complete``).  No fixed timeout — the printer's own
        status tracking handles errors/stalls.  A connectivity health-check
        every 0.5 s catches disconnects that wouldn't trigger a callback.

        A disconnect is tolerated for :data:`MACRO_DISCONNECT_GRACE_SECONDS`.
        It used to end the wait on the first offline poll, which turned an
        ordinary MQTT blip into "Swap macro 'Start Sequence' failed: Printer
        disconnected during macro execution" — reported from a farm whose log
        carries 11 disconnects and 20 reconnects in 9h24m. A swap sequence runs
        for tens of seconds, so the window was wide open, and the resulting
        failed print armed the plate-clear gate and stalled the queue.

        If contact never returns the wait still stops — proceeding without
        knowing whether the bed was prepared is worse than a false failure — but
        the message says the macro's state is *unknown*, not that it failed, so
        the operator is pointed at the network rather than at their macro.

        Returns ``(success, message)``.
        """
        from backend.app.services.macro_executor import send_macro_and_await_ack

        if may_run is not None and not may_run():
            return False, "Print superseded"
        client = self._clients.get(printer_id)
        if not client:
            return False, "Printer not connected"

        model = self._models.get(printer_id)

        # Register the completion waiter BEFORE the send: _broadcast_macro_complete
        # .set()s it when bambu_mqtt fires on_macro_complete, and a completion
        # that arrived between the ACK and a later registration found no waiter —
        # this wait has no timeout, so it would never have ended.
        event = asyncio.Event()
        result: dict = {"status": "pending", "message": ""}
        waiter = (event, result)
        self._macro_waiters[printer_id] = waiter

        offline_since: float | None = None
        watched = client  # identity, so a swap can be named rather than guessed at
        try:
            if on_send is not None:
                await on_send()
            ack_ok, ack_msg = await send_macro_and_await_ack(client, gcode, macro_name, model)
            if may_run is not None and not may_run():
                return False, "Print superseded"
            if not ack_ok:
                return False, ack_msg

            while not event.is_set():
                if may_run is not None and not may_run():
                    return False, "Print superseded"
                # Re-read every poll instead of watching the captured `client`.
                # ``connect_printer`` does not mutate a client, it REPLACES the
                # entry in ``self._clients`` — so a reference captured before the
                # loop is orphaned by any reconnect and reports disconnected for
                # ever, whatever the real printer is doing.
                #
                # That made this grace period unsatisfiable rather than generous:
                # measured on a farm's log, five macro waits went offline, five
                # gave up at the limit, and not one ever recovered. All five began
                # within half a second of BamDude's own staleness reconnect —
                # ``ensure_fresh_connection_for_printer``, called from dispatch and
                # the scheduler, which recycles a link older than
                # ``mqtt_connection_timeout``. So the dispatcher, placing the next
                # job, was killing the macro still running on that same printer,
                # and no length of grace could have helped: the object being
                # watched was already dead.
                #
                # The completion side was always reconnect-safe — the waiter is
                # keyed by printer_id and ``on_macro_complete`` is re-bound to the
                # new client — so this poll was the only thing holding a stale
                # reference.
                live = self._clients.get(printer_id)

                if live is not None and live is not watched:
                    logger.info(
                        "[MACRO-WAIT] Printer %s reconnected while macro '%s' was running — following the new "
                        "connection",
                        printer_id,
                        macro_name,
                    )
                    watched = live

                if live is not None and live.state.connected:
                    if offline_since is not None:
                        logger.info(
                            "[MACRO-WAIT] Printer %s came back after %.1fs offline — still waiting for macro '%s'",
                            printer_id,
                            asyncio.get_running_loop().time() - offline_since,
                            macro_name,
                        )
                        offline_since = None
                else:
                    now = asyncio.get_running_loop().time()
                    if offline_since is None:
                        offline_since = now
                        logger.warning(
                            "[MACRO-WAIT] Printer %s went offline while running macro '%s' — "
                            "holding for up to %.0fs in case it reconnects",
                            printer_id,
                            macro_name,
                            MACRO_DISCONNECT_GRACE_SECONDS,
                        )
                    elif now - offline_since >= MACRO_DISCONNECT_GRACE_SECONDS:
                        logger.error(
                            "[MACRO-WAIT] Printer %s stayed offline for %.0fs during macro '%s' — "
                            "giving up; whether the macro ran is unknown",
                            printer_id,
                            now - offline_since,
                            macro_name,
                        )
                        # Deliberately not "the macro failed": we do not know
                        # that. The printer may well have run it. Naming the
                        # cause sends the operator to the network instead of to
                        # their macro definition.
                        return False, (
                            "Lost contact with the printer while the macro was running, and it did not come "
                            f"back within {MACRO_DISCONNECT_GRACE_SECONDS:.0f}s – whether the macro ran is unknown"
                        )
                await asyncio.sleep(0.5)
        finally:
            if self._macro_waiters.get(printer_id) is waiter:
                self._macro_waiters.pop(printer_id, None)

        # The completion event is the authority, not the socket: a printer that
        # reports the macro done and drops immediately after has still done it.
        return result["status"] == "completed", result.get("message", "")

    def stop_print(self, printer_id: int) -> bool:
        """Stop the current print on a connected printer."""
        if printer_id in self._clients:
            return self._clients[printer_id].stop_print()
        return False

    async def wait_for_cooldown(
        self,
        printer_id: int,
        target_temp: float = 50.0,
        timeout: int = 600,
        check_interval: int = 10,
    ) -> bool:
        """Wait for the nozzle to cool down to a safe temperature.

        Args:
            printer_id: The printer to monitor
            target_temp: Target temperature to wait for (default 50°C)
            timeout: Maximum seconds to wait (default 600s = 10 min)
            check_interval: Seconds between temperature checks (default 10s)

        Returns:
            True if cooled down, False if timeout or not connected
        """
        import logging

        logger = logging.getLogger(__name__)

        elapsed = 0
        while elapsed < timeout:
            state = self.get_status(printer_id)
            if not state or not state.connected:
                logger.warning("Printer %s disconnected during cooldown wait", printer_id)
                return False

            # Check nozzle temperature (and nozzle_2 for dual extruders)
            nozzle_temp = state.temperatures.get("nozzle", 0)
            nozzle_2_temp = state.temperatures.get("nozzle_2", 0)
            max_temp = max(nozzle_temp, nozzle_2_temp)

            if max_temp <= target_temp:
                logger.info("Printer %s cooled down to %s°C", printer_id, max_temp)
                return True

            logger.debug("Printer %s nozzle at %s°C, waiting for %s°C...", printer_id, max_temp, target_temp)
            await asyncio.sleep(check_interval)
            elapsed += check_interval

        logger.warning("Printer %s cooldown timeout after %ss", printer_id, timeout)
        return False

    def send_drying_command(
        self,
        printer_id: int,
        ams_id: int,
        temp: int,
        duration: int,
        mode: int = 1,
        filament: str = "",
        rotate_tray: bool = False,
    ) -> bool:
        """Send AMS drying command to printer."""
        if printer_id not in self._clients:
            return False
        return self._clients[printer_id].send_drying_command(ams_id, temp, duration, mode, filament, rotate_tray)

    @contextmanager
    def transfer_in_progress(self, printer_id: int):
        """Hold the MQTT stale detector off this printer for the length of a file transfer.

        The client is captured on entry: if ``connection_watchdog`` rebuilds the
        session mid-transfer, the hold is released on the object that took it and
        never lands on the new one. No client — nothing to hold.
        """
        client = self._clients.get(printer_id)
        if client is not None:
            client.begin_transfer()
        try:
            yield
        finally:
            if client is not None:
                client.end_transfer()

    async def confirm_heard_after_transfer(self, printer_id: int, *, timeout: float = 10.0, poll: float = 0.5) -> bool:
        """Has the printer spoken since its last file transfer ended? Asks, and waits (bounded), if not.

        The stale detector gives a printer a full ``STALE_TIMEOUT`` after an
        upload before calling silence a dead session, so ``is_connected`` alone
        cannot tell a printer that has not spoken yet from a session that died
        during the upload. A full report answers that; nothing within ``timeout``
        means the caller should reconnect rather than publish into the void.
        """
        client = self._clients.get(printer_id)
        if client is None or not client.silent_since_transfer():
            return True
        client.request_status_update()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(poll)
            if not client.silent_since_transfer():
                return True
        return False

    def request_status_update(self, printer_id: int) -> bool:
        """Request a full status update from the printer.

        This sends a 'pushall' command to get the latest data including nozzle info.
        """
        if printer_id in self._clients:
            return self._clients[printer_id].request_status_update()
        return False

    # Probe budget for test_connection (#1445). Was a fixed 2s sleep, which was
    # too short for P1S firmware whose broker / TLS handshake routinely takes
    # 3–5s to surface a CONNACK on a cold MQTT session. We now poll up to
    # PROBE_TIMEOUT_SECONDS and early-return the moment we see connected=True,
    # so happy-path connections still finish in ~1–2s and slow brokers get the
    # headroom they need instead of getting falsely rejected.
    PROBE_TIMEOUT_SECONDS = 8.0
    PROBE_POLL_INTERVAL_SECONDS = 0.2

    async def test_connection(
        self,
        ip_address: str,
        serial_number: str,
        access_code: str,
    ) -> dict:
        """Test connection to a printer without persisting.

        Polls for up to PROBE_TIMEOUT_SECONDS and tears the probe client down
        off-loop. The teardown matters: `client.disconnect()` ends in paho's
        `loop_stop()` which `join()`s the network thread — if the thread is
        still mid-TLS-handshake to a slow printer, that join blocks the
        asyncio event loop and every other HTTP request queues behind it. The
        original synchronous teardown produced the #1445 "Docker container
        hangs" symptom on P1S when called from POST /printers/.
        """
        client = BambuMQTTClient(
            ip_address=ip_address,
            serial_number=serial_number,
            access_code=access_code,
        )

        try:
            client.connect()
            deadline = asyncio.get_running_loop().time() + self.PROBE_TIMEOUT_SECONDS
            while not client.state.connected and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(self.PROBE_POLL_INTERVAL_SECONDS)

            result = {
                "success": client.state.connected,
                "state": client.state.state if client.state.connected else None,
                "model": client.state.raw_data.get("device_model"),
            }
        finally:
            # Off-loop teardown — see docstring. paho's loop_stop() joins the
            # network thread which may still be in a slow TLS handshake.
            await asyncio.to_thread(client.disconnect)

        return result

    async def _broadcast_macro_complete(self, printer_id: int, macro_name: str, status: str):
        """Notify waiting dispatch pipeline, then broadcast via WebSocket."""
        # Unblock the dispatch pipeline first — it's blocking on the Event.
        waiter = self._macro_waiters.get(printer_id)
        if waiter:
            event, result = waiter
            result["status"] = status
            result["message"] = f"Macro '{macro_name}' {status}"
            event.set()

        from backend.app.core.websocket import ws_manager

        printer_name = self._printer_info.get(printer_id)
        await ws_manager.broadcast(
            {
                "type": "macro_executed",
                "data": {
                    "printer_id": printer_id,
                    "printer_name": printer_name.name if printer_name else str(printer_id),
                    "macro_name": macro_name,
                    "status": status,
                    "success": status == "completed",
                    "message": f"Macro '{macro_name}' {status}",
                },
            }
        )


def get_derived_status_name(state: PrinterState, model: str | None = None) -> str | None:
    """
    Compute a human-readable status name based on printer state.

    Uses stg_cur when available, otherwise derives status from temperature data
    when the printer is heating before a print starts.

    Args:
        state: The printer state to analyze
        model: Optional printer model for model-specific workarounds
    """
    # Macro executing - show macro name instead of default "Printing" text
    if state.macro_executing and state.stg_cur == 0:
        return f"Executing: {state.macro_executing}"

    # A1/A1 Mini firmware bug: some versions report stg_cur=0 when idle
    # Only correct this specific case (IDLE + stg_cur=0) for affected models
    if state.state == "IDLE" and state.stg_cur == 0 and has_stg_cur_idle_bug(model):
        return None

    # If we have a valid calibration stage, use it
    # X1 models use -1 for idle, A1/P1 models use 255 for idle
    # Valid stage numbers are 0-254
    if 0 <= state.stg_cur < 255:
        return get_stage_name(state.stg_cur)

    # If not in RUNNING state, no derived status needed
    if state.state != "RUNNING":
        return None

    # Check if we're in an early phase where temperatures are heating
    temps = state.temperatures or {}
    progress = state.progress or 0

    # Only derive heating status when progress is very low (< 2%)
    # This indicates we're in the preparation phase, not actually printing
    if progress >= 2:
        return None

    # Check bed temperature - if target is set and current is significantly below
    bed_temp = temps.get("bed", 0)
    bed_target = temps.get("bed_target", 0)

    # Check nozzle temperature
    nozzle_temp = temps.get("nozzle", 0)
    nozzle_target = temps.get("nozzle_target", 0)

    # Temperature thresholds: consider "heating" if more than 10°C below target
    TEMP_THRESHOLD = 10

    # Determine what's heating (prioritize bed since it takes longer)
    if bed_target > 30 and (bed_target - bed_temp) > TEMP_THRESHOLD:
        return "Heating heatbed"
    elif nozzle_target > 30 and (nozzle_target - nozzle_temp) > TEMP_THRESHOLD:
        return "Heating nozzle"

    # If targets are set but we're close to them, we might be in final prep
    if bed_target > 30 or nozzle_target > 30:
        if progress == 0 and state.layer_num == 0:
            return "Preparing"

    return None


_PLATE_ID_RE = re.compile(r"plate_(\d+)\.gcode")


def parse_plate_id(gcode_file: str | None) -> int | None:
    """Extract the 1-indexed plate number from a Bambu gcode_file path.

    Returns None when the path is missing or has no ``plate_N.gcode`` segment.
    Shared by the REST status route and the WebSocket push path so both agree
    on the value sent to the frontend (upstream #881 follow-up).
    """
    if not gcode_file:
        return None
    match = _PLATE_ID_RE.search(gcode_file)
    return int(match.group(1)) if match else None


def resolve_plate_id(state: PrinterState) -> int | None:
    """Resolve the active plate number from a PrinterState (#1166).

    Some firmware versions (e.g. P1S 01.10.00.00) put only the .3mf filename
    in ``print.gcode_file``, so :func:`parse_plate_id` returns None and the
    printer card / cover endpoint falls back to plate 1 — wrong thumbnail
    on multi-plate prints. When BamDude dispatched the print itself we
    already know the right plate, so we prefer that over the gcode_file
    echo. The subtask check prevents stale values from a previous
    BamDude-dispatched print bleeding into a Studio-direct print on the
    same printer.
    """
    dispatched_plate = getattr(state, "dispatched_plate_id", None)
    dispatched_subtask = getattr(state, "dispatched_subtask", None)
    if (
        dispatched_plate is not None
        and dispatched_subtask is not None
        and state.subtask_name
        and dispatched_subtask == state.subtask_name
    ):
        return dispatched_plate
    return parse_plate_id(state.gcode_file)


def nozzle_wiring(state: PrinterState) -> dict | None:
    """Which nozzle each AMS is wired to, for the runout hint (upstream cacaaf4da).

    ``None`` with a Filament Track Switch fitted: behind it an AMS can feed
    either nozzle, and the map can still hold an AMS's wiring from before it
    moved onto the switch.
    """
    if state.fila_switch and state.fila_switch.installed:
        return None
    return state.ams_extruder_map


def tray_layout_of(printer_id: int | None, manager=None, model: str | None = None) -> TrayLayout:
    """A printer's tray numbering through ``manager`` (the global one when None); no layout when unknown.

    For readers that are handed a manager: anything that is not a
    ``TrayLayout`` (a stand-in) is no layout, which every other printer reads
    the same without.
    """
    from backend.app.utils.tray_ids import NO_LAYOUT

    source = printer_manager if manager is None else manager
    try:
        layout = source.tray_layout(printer_id, model) if model is not None else source.tray_layout(printer_id)
    except Exception:
        return NO_LAYOUT
    return layout if isinstance(layout, TrayLayout) else NO_LAYOUT


def rack_state_of(printer_id: int | None, manager=None):
    """A printer's direct rack through ``manager`` (the global one when None); ``NO_RACK`` when unknown or a stand-in."""
    from backend.app.utils.direct_rack import NO_RACK, RackState

    source = printer_manager if manager is None else manager
    try:
        rack = source.rack_state(printer_id)
    except Exception:
        return NO_RACK
    return rack if isinstance(rack, RackState) else NO_RACK


def _trays_on_extruder(
    raw_slot: int,
    ams_layout: list[tuple[int, bool]],
    active_extruder: int | None,
    ams_extruder_map: dict | None,
) -> set[int] | None:
    """The global trays a local ``raw_slot`` can be on the AMS units wired to ``active_extruder``.

    An AMS-HT's one tray answers for slot 0. ``None`` when the wiring is
    unknown — and an AMS the map does not name makes it unknown too.
    """
    if active_extruder is None or not ams_extruder_map:
        return None
    trays: set[int] = set()
    for ams_id, is_ht in ams_layout:
        nozzle = ams_extruder_map.get(str(ams_id))
        if nozzle is None:
            return None
        if nozzle != active_extruder:
            continue
        if not is_ht:
            trays.add(global_tray_id(ams_id, raw_slot))
        elif raw_slot == 0:
            trays.add(ams_id)
    return trays


def resolve_expected_tray(
    raw_slot: int | None,
    ams_layout: list[tuple[int, bool]],
    mapping_raw: object,
    active_extruder: int | None = None,
    ams_extruder_map: dict | None = None,
    layout: TrayLayout | None = None,
) -> int | None:
    """Globalise a raw firmware ``tray_tar``/``tray_pre`` value for the runout UI.

    The firmware reports the target/previous slot as a bare number whose meaning
    depends on the AMS layout (see ``PrinterState.tray_tar``). This mirrors the
    ``tray_now`` handling so the resolved ID lines up with what the AMS graphic
    already highlights via ``ams_id*4 + slot`` (upstream #2587).

    ``ams_layout`` is a list of ``(ams_id, is_ams_ht)`` for the connected units.

    - ``255``/``-1`` (none/idle) → ``None``
    - ``254`` (external spool) → ``254``
    - ``128``-``135`` (AMS-HT) → already global, returned as-is
    - ``0``-``3`` local slot:
        * exactly one regular AMS → ``ams_id*4 + slot``
        * several regular AMS → resolved via the snow-encoded ``mapping`` field
          (each entry = ``ams_hw_id*256 + slot``; ``65535`` = unmapped), then
          narrowed to the AMS wired to ``active_extruder`` (``ams_extruder_map``
          — see ``nozzle_wiring``), or ``None`` when it stays ambiguous (honest
          "can't determine")
        * no regular AMS → ``None``
    - ``4``-``15`` → already a global regular-AMS ID, returned as-is

    Returns ``None`` for anything it can't place, so the caller surfaces a
    "check the printer" message instead of pointing at the wrong slot.

    On a direct-connected rack (``layout.direct_rack``) the MQTT layer has
    already made the value global (``BambuMQTTClient._direct_rack_tray``); it
    is returned when it names one of the printer's sources.
    """
    if raw_slot is None or raw_slot in (255, -1):
        return None
    if layout is not None and layout.direct_rack:
        return raw_slot if layout.is_journal_tray(raw_slot) else None
    if raw_slot == 254:
        return 254
    if is_ams_ht_id(raw_slot):
        return raw_slot
    if 0 <= raw_slot <= 3:
        regular = [ams_id for ams_id, is_ht in ams_layout if not is_ht]
        if len(regular) == 1:
            return global_tray_id(regular[0], raw_slot)
        if len(regular) > 1:
            candidates: set[int] = set()
            for value in mapping_raw if isinstance(mapping_raw, list) else []:
                split = split_wire_slot(value) if isinstance(value, int) else None
                if split is None:
                    continue
                ams_hw_id, slot = split
                if 0 <= ams_hw_id <= 3 and wire_local_slot(slot) == raw_slot:
                    candidates.add(global_tray_id(ams_hw_id, raw_slot))
                elif is_ams_ht_id(ams_hw_id) and raw_slot == 0:
                    candidates.add(ams_hw_id)
            if len(candidates) == 1:
                return candidates.pop()
            # The print paused on the active nozzle, so the slot is on an AMS
            # that feeds it.
            narrowed = _trays_on_extruder(raw_slot, ams_layout, active_extruder, ams_extruder_map)
            if narrowed is None:
                return None
            if candidates:
                narrowed &= candidates
            return narrowed.pop() if len(narrowed) == 1 else None
        return None
    if 4 <= raw_slot <= 15:
        return raw_slot
    # 24-27 = A2L AMS-Lite (normalised unit 6) global tray ids, already resolved.
    if 24 <= raw_slot <= 27:
        return raw_slot
    return None


# Moved here from the status route: the WebSocket payload needs the same
# list, and the card renders its fans from nothing else. Leaving it in the
# route meant a fan speed reached the browser only on the next poll.
def _airduct_fans(model: str | None, state) -> list[AirductFan]:
    """The fans this printer reports through ``device.airduct``, named (#2576).

    Presence in ``airduct_parts`` is the hardware check — the printer lists only
    fitted parts, which matters on the P2S where the second auxiliary fan and
    the exhaust fan are both add-on kits.

    The label comes from the mirrored per-model config and depends on the
    airduct mode, because the same part id is a different fan on different
    models: part 10 is the LEFT aux on a P2S and the RIGHT one on an X2D. See
    ``printer_configs.airduct_fan_label``.

    Sorted by part id so the badges keep a stable order across pushes rather
    than following dict insertion, which follows whatever order the printer
    happened to send.
    """
    fans: list[AirductFan] = []
    mode_id = airduct_mode_effective(state)
    for part_id, part in sorted(airduct_parts_effective(state, model).items()):
        # Air doors are in the same list (type 1) and are not fans.
        if part.get("type") not in (0, None):
            continue
        # The effective mode, not the raw one: an old-protocol printer keys
        # its fan names under "-1", which is what converse_to_duct stamps.
        label_key, label = airduct_fan_label(model, mode_id, state.airduct_sub_mode, part_id)
        control = airduct_fan_control(state, part_id)
        fans.append(
            AirductFan(
                part_id=part_id,
                speed=int(part.get("state", 0)),
                range_start=int(part.get("range_start", 0)),
                range_end=int(part.get("range_end", 100)),
                control=control,
                controllable=control == FAN_CTRL,
                label_key=label_key,
                label=label,
            )
        )
    return fans


def wire_tray_state(tray: dict) -> int | None:
    """The ``state`` both status shapers give an AMS slot — one rule, two payloads.

    P1S / A1 Mini physically-empty-slot signal (#1322 follow-up): for a truly
    empty slot the firmware sends only ``{"id": N}`` — no state, no tray_type,
    no anything else. Treat that as the firmware's "no spool" indicator
    (state=9) so the assign-spool path in inventory.py can short-circuit a MQTT
    publish the firmware would silently drop anyway. The post-"Reset Slot" A1
    Mini BMCU case sends a populated payload (state=3, tray_type="") —
    different shape, doesn't match this guard, still attempts the MQTT push per
    the #1322 root fix. Steady-state populated-payload empty signal is handled
    at the MQTT-merge layer in ``bambu_mqtt`` via ``tray_exist_bits``; this
    stays as belt-and-suspenders for paths that skip that merge.

    ⚠️ The WebSocket payload and the REST status MUST both ask this: the
    frontend replaces one with the other, and a REST status without the rule
    turned an empty P1S slot into "spool loaded, slot not configured" on every
    fallback poll (2026-11-01).
    """
    state_val = tray.get("state")
    if state_val is None and len(tray) == 1 and "id" in tray:
        state_val = 9
    return state_val


# BS ``DevFilaColorType`` — ⚠️ 0 is MULTI and 2 is SINGLE, not the other way
# round, so a bare ``ctype: 0`` must never be read as "no type".
FILA_CTYPE_MULTI = 0
FILA_CTYPE_GRADIENT = 1
FILA_CTYPE_SINGLE = 2


def _tray_remain_g(tray: dict) -> int:
    """The firmware's own grams-remaining for a tray, or -1 when it has none.

    BS reads this from both its tray parsers with a default of -1
    (``DevFilaSystemParser`` and ``parse_vt_tray``), and prefers it over the
    percentage wherever it is present.

    ⚠️ **This is not a weight measurement, and no hardware measures weight.**
    Bambu's AMS — including the 2 Pro — derives remaining filament from the RFID
    tag plus how far the spool has turned; a load cell is an open feature
    request, not a product. So the figure exists only for tagged spools and is
    ``-1`` everywhere else. Reading it costs nothing and means the number is
    used the day firmware or hardware starts providing it.
    """
    raw = tray.get("remain_g")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return -1
    return int(raw)


def _tray_colours(tray: dict, fallback_colour: str | None) -> tuple[list[str], int]:
    """Every colour a tray carries, plus how it should be read.

    BS applies both fallbacks in each of its two tray parsers, and we follow
    them so a caller never has to special-case a firmware that omits a field:

    * no ``cols`` → the single ``tray_color``, as a one-item list;
    * no ``ctype`` → derived from the list, ``len > 1`` being MULTI.

    Colours are returned without the leading ``#`` and lower-cased, matching
    ``tray_color`` elsewhere in this response so the frontend has one shape to
    handle.
    """
    raw = tray.get("cols")
    cols: list[str] = []
    if isinstance(raw, list):
        cols = [str(c).replace("#", "").lower() for c in raw if isinstance(c, str) and c]
    if not cols and fallback_colour:
        cols = [fallback_colour.replace("#", "").lower()]

    ctype = tray.get("ctype")
    if not isinstance(ctype, int) or isinstance(ctype, bool):
        ctype = FILA_CTYPE_MULTI if len(cols) > 1 else FILA_CTYPE_SINGLE
    return cols, ctype


def _ams_temp(raw: object) -> float | None:
    """The AMS unit temperature as a finite number, or ``None`` when it is not one.

    The printer sends it as text. NaN or infinity would put a token in the
    WebSocket frame that the browser's ``JSON.parse`` rejects, dropping the
    whole status push (upstream 113f08a1a).
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _tag_or_none(value: object, blank: str) -> str | None:
    """An RFID field, or ``None`` for the firmware's "no tag" values."""
    if value in (None, "", blank):
        return None
    return value


def _status_tray(**fields) -> AMSTray:
    """An ``AMSTray`` that survives a value the schema cannot read.

    The push used to copy whatever the printer sent; built through the model, one
    uncoercible value would raise and drop the printer's whole status push. Such
    a field falls back to its default instead — the rest of the tray stands.
    """
    try:
        return AMSTray(**fields)
    except ValidationError as error:
        unreadable = {str(item["loc"][0]) for item in error.errors() if item.get("loc")} - {"id"}
        logger.debug("status tray %s: unreadable %s", fields.get("id"), sorted(unreadable))
        return AMSTray(**{name: value for name, value in fields.items() if name not in unreadable})


def ams_units_for(
    state: PrinterState,
    printer_id: int | None,
    drying_targets: dict[int, dict] | None,
    resolve_slot_k=None,
) -> list[AMSUnit]:
    """Every AMS unit of a printer state, as BOTH status payloads carry it.

    The REST status and the WebSocket push describe the same card, and the page
    replaces the whole ``ams`` list with whichever arrived last. While each
    shaper built its own units they drifted in both directions: the REST answer
    had no ``dry_status`` / ``dry_sub_status`` / ``dry_sf_reason`` (a unit that
    cannot dry offered Start after every refetch) and the push had no ``cols``
    / ``ctype`` / ``remain_g`` (a multi-colour spool was drawn in one colour
    until the next refetch). Upstream 113f08a1a. Build a unit HERE and nowhere
    else; ``tests/integration/test_status_shapers_agree.py`` compares the two
    payloads key for key.

    ``drying_targets`` is the per-AMS active-cycle cache
    (``{ams_id: {"filament": str, "temp": int}}``): Bambu does not echo the
    chosen filament and temperature on the per-tick AMS push.
    """
    raw_data = state.raw_data or {}
    raw_units = raw_data.get("ams")
    if not isinstance(raw_units, list):
        return []

    # K value for a slot's bound profile, resolved against the nozzle the slot
    # feeds — see kprofile_lookup. A caller that shapes the external holder too
    # hands in the one it built.
    resolve_slot_k = resolve_slot_k or build_slot_k_resolver(state)
    units: list[AMSUnit] = []
    for ams_data in raw_units:
        if not isinstance(ams_data, dict):
            continue
        ams_id_int = int(ams_data.get("id", 0))
        trays: list[AMSTray] = []
        for tray in ams_data.get("tray", []):
            tray_id = int(tray.get("id", 0))
            # Get K value: first try tray's k field, then lookup from K-profiles
            k_value = tray.get("k")
            cali_idx = tray.get("cali_idx")
            if k_value is None:
                k_value = resolve_slot_k(cali_idx, ams_id_int, tray_id)

            cols, ctype = _tray_colours(tray, tray.get("tray_color"))
            # The spool behind an advertised profile. The live fields stay
            # exactly as the printer reports them — the browser draws what the
            # machine shows and labels it with what is really loaded; ``None``
            # whenever nothing was masked on this slot.
            entry = _overlay.effective(printer_id, ams_id_int, tray_id, tray) if printer_id is not None else None
            trays.append(
                _status_tray(
                    id=tray_id,
                    actual=(
                        AmsTrayActual(
                            tray_color=entry.actual_color,
                            tray_type=entry.actual_material,
                            tray_info_idx=entry.actual_variant,
                            cols=list(entry.actual_cols),
                        )
                        if entry
                        else None
                    ),
                    tray_color=tray.get("tray_color"),
                    cols=cols,
                    ctype=ctype,
                    tray_type=tray.get("tray_type"),
                    tray_sub_brands=tray.get("tray_sub_brands"),
                    tray_id_name=tray.get("tray_id_name"),
                    tray_info_idx=tray.get("tray_info_idx"),
                    remain=tray.get("remain", 0),
                    remain_g=_tray_remain_g(tray),
                    k=k_value,
                    cali_idx=cali_idx,
                    tag_uid=_tag_or_none(tray.get("tag_uid"), "0000000000000000"),
                    tray_uuid=_tag_or_none(tray.get("tray_uuid"), "00000000000000000000000000000000"),
                    nozzle_temp_min=tray.get("nozzle_temp_min"),
                    nozzle_temp_max=tray.get("nozzle_temp_max"),
                    drying_temp=tray.get("drying_temp"),
                    drying_time=tray.get("drying_time"),
                    state=wire_tray_state(tray),
                    # Firmware's authoritative "spool physically present" bit
                    # (tray_exist_bits, upstream #2527).
                    exists=tray.get("exists"),
                )
            )
        # Percentage only. The 1-5 ``humidity`` index is never substituted for
        # one -- it is inverted, so it would read as the opposite of what it
        # means (#3140). See utils/ams_humidity.
        humidity_pct = ams_humidity_percent(ams_data)
        humidity_value = int(round(humidity_pct)) if humidity_pct is not None else None

        # An AMS-HT is its unit id 128-135, never "a unit that listed one tray":
        # a regular AMS that listed one of its trays was drawn as an AMS-HT.
        is_ams_ht = is_ams_ht_id(ams_id_int)
        # The unit's AMS type (``info`` bits 0-3, sticky; else told from the id).
        type_pair = unit_type(ams_data)
        ams_type = int(type_pair[1]) if type_pair is not None else None
        is_rack_ams = is_zmulti(ams_type)
        zones = _drying_zones(ams_data) if is_rack_ams else []
        if is_rack_ams and humidity_value is None:
            # A rack AMS reports temperature and humidity per zone (Studio BS62
            # falls back to the zones; upstream saw none on the unit itself).
            ambient = next((z for z in zones if not z.can_dry), zones[0] if zones else None)
            if ambient is not None:
                humidity_value = ambient.humidity

        # Active-cycle filament + target temperature for the drying badge:
        # the cached target of the last send_drying_command first, then the
        # loaded trays, but only when they agree on a filament type — see
        # uniform_tray_drying_hint.
        target = (drying_targets or {}).get(ams_id_int) or {}
        dry_target_temp: int | None = None
        dry_filament: str | None = None
        # The cycle's length as sent, for the drying popover's progress bar
        # (upstream #3892). Unknown, like the temperature, for a cycle started
        # at the printer or before BamDude restarted.
        dry_duration_hours: int | None = None
        try:
            dry_duration_hours = int(target["duration_hours"]) if target.get("duration_hours") else None
        except (TypeError, ValueError):
            dry_duration_hours = None
        temp_val = target.get("temp")
        fil_val = target.get("filament") or ""
        if temp_val is not None:
            try:
                dry_target_temp = int(temp_val)
            except (TypeError, ValueError):
                dry_target_temp = None
        if fil_val:
            dry_filament = str(fil_val)
        if dry_target_temp is None or not dry_filament:
            hint_filament, hint_temp = uniform_tray_drying_hint(
                [(tray.tray_type or "", tray.drying_temp) for tray in trays]
            )
            if not dry_filament:
                dry_filament = hint_filament
            if dry_target_temp is None:
                dry_target_temp = hint_temp

        units.append(
            AMSUnit(
                id=ams_id_int,
                humidity=humidity_value,
                temp=_ams_temp(ams_data.get("temp")),
                is_ams_ht=is_ams_ht,
                tray=trays,
                # Serial number: Bambu MQTT uses "sn" key on AMS unit objects
                serial_number=str(ams_data.get("sn") or ams_data.get("serial_number") or ""),
                # Firmware version: populated by _handle_version_info from get_version
                sw_ver=str(ams_data.get("sw_ver") or ""),
                # Drying: dry_time > 0 means drying is active (minutes remaining)
                dry_time=int(ams_data.get("dry_time") or 0),
                # The timer is held but not running - no cycle behind it.
                dry_countdown_stalled=is_countdown_parked(ams_data),
                # Drying status from info hex bits (0=Off, 1=Checking, 2=Drying, 3=Cooling, etc.)
                dry_status=int(ams_data.get("dry_status") or 0),
                dry_sub_status=int(ams_data.get("dry_sub_status") or 0),
                # Cannot-dry reasons from firmware (e.g. 1=InsufficientPower, 8=NeedPluginPower)
                dry_sf_reason=list(ams_data.get("dry_sf_reason") or []),
                dry_target_temp=dry_target_temp,
                dry_filament=dry_filament,
                dry_duration_hours=dry_duration_hours,
                # Module type: "ams", "n3f", "n3s" (from get_version)
                module_type=str(ams_data.get("module_type") or ""),
                ams_type=ams_type,
                slot_count=len(trays),
                is_rack_ams=is_rack_ams,
                drying_zones=zones,
                # As ``drying_preflight.has_dryer``: an AMS 3H by its zone, an AMS 3P by the module.
                rack_dryer=(
                    any(z.can_dry for z in zones)
                    if ams_type == int(AmsType.ZMULTI_A)
                    else bool(ams_data.get("ht_dryer"))
                    if ams_type == int(AmsType.ZMULTI_B)
                    else False
                ),
                **_rack_dryer_fields(ams_data, zones, is_rack_ams),
            )
        )
        if is_rack_ams and units[-1].temp is None and zones:
            ambient = next((z for z in zones if not z.can_dry), zones[0])
            units[-1].temp = ambient.temp
    return units


def _rack_dryer_fields(ams_data: dict, zones: list[AMSDryingZone], is_rack_ams: bool) -> dict:
    """``dryer_slots`` / ``dryer_humidity`` / ``dryer_temp`` of a rack AMS's dryer, for the drying popover (#3892).

    The slots ``direct_rack.lift_rack_drying`` put on the unit (an AMS 3H's
    drying zone, the P3C module's slots on an AMS 3P); the temperature of the
    unit's zone of those slots, where it reports one.
    """
    if not is_rack_ams:
        return {}
    from backend.app.utils.direct_rack import dry_zone_slots

    slots = list(dry_zone_slots(ams_data))
    zone = next((z for z in zones if z.can_dry and sorted(z.slots) == slots), None)
    humidity = ams_data.get("dry_zone_humidity")
    return {
        "dryer_slots": slots,
        "dryer_humidity": int(round(humidity))
        if isinstance(humidity, (int, float)) and not isinstance(humidity, bool)
        else None,
        "dryer_temp": zone.temp if zone is not None else None,
    }


def _drying_zones(ams_data: dict) -> list[AMSDryingZone]:
    """A rack AMS's ``zone_info`` (Studio ``DevAmsZone``), for showing only.

    A zone can dry iff it holds exactly two slots (``DevAmsZone::SupportDrying``);
    its drying phase is ``info`` bits 4-7, as a unit's.
    """
    zones: list[AMSDryingZone] = []
    for zone in ams_data.get("zone_info") or []:
        if not isinstance(zone, dict):
            continue
        slots: list[int] = []
        for raw in zone.get("zone_slots") or []:
            try:
                slot = int(raw)
            except (TypeError, ValueError):
                continue
            if slot >= 0 and slot not in slots:
                slots.append(slot)
        dry_status = 0
        try:
            dry_status = (int(str(zone["info"]), 16) >> 4) & 0xF if zone.get("info") is not None else 0
        except (TypeError, ValueError):
            dry_status = 0
        humidity = ams_humidity_percent(zone)
        try:
            zone_id = int(zone.get("zone_id", len(zones)))
        except (TypeError, ValueError):
            zone_id = len(zones)
        try:
            dry_time = int(zone.get("dry_time") or 0)
        except (TypeError, ValueError):
            dry_time = 0
        zones.append(
            AMSDryingZone(
                zone_id=zone_id,
                slots=slots,
                temp=_ams_temp(zone.get("temp")),
                humidity=int(round(humidity)) if humidity is not None else None,
                dry_status=dry_status,
                dry_time=dry_time,
                can_dry=len(slots) == 2,
            )
        )
    return zones


def nozzle_rack_entries(state: PrinterState) -> list[dict]:
    """The nozzle rack of a printer state, in the schema's names (``NozzleRackSlot``), for both payloads.

    Maps the raw MQTT names (type / diameter) to the schema's. A push replaces
    the whole rack, so every field travels each time — without
    ``filament_type`` every push dropped the slot's material label (upstream
    808e461c5). A direct rack's ``addr_id`` also gives the PrintTool number.
    """
    entries: list[dict] = []
    for n in state.nozzle_rack or []:
        addr_id = n.get("addr_id")
        entries.append(
            {
                "id": n.get("id", 0),
                "nozzle_type": n.get("type", ""),
                "nozzle_diameter": n.get("diameter", ""),
                "wear": n.get("wear"),
                "stat": n.get("stat"),
                "max_temp": n.get("max_temp", 0),
                "serial_number": n.get("serial_number", ""),
                "filament_color": n.get("filament_color", ""),
                "filament_id": n.get("filament_id", ""),
                "filament_type": n.get("filament_type", ""),
                "print_time_s": n.get("print_time_s"),
                "switch_count": n.get("switch_count"),
                "addr_id": addr_id,
                "print_tool": addr_id + 1 if isinstance(addr_id, int) else None,
                "current_temp": n.get("current_temp"),
                "target_temp": n.get("target_temp"),
                "temp_status": n.get("temp_status"),
                "bind_ams": n.get("bind_ams"),
            }
        )
    return entries


def vt_trays_for(state: PrinterState, resolve_slot_k=None) -> list[AMSTray]:
    """The external spool holder(s) of a printer state, as both status payloads carry them."""
    raw_data = state.raw_data or {}
    vt_tray_raw = raw_data.get("vt_tray")
    if isinstance(vt_tray_raw, dict):
        vt_tray_raw = [vt_tray_raw]
    elif not isinstance(vt_tray_raw, list):
        return []

    resolve_slot_k = resolve_slot_k or build_slot_k_resolver(state)
    trays: list[AMSTray] = []
    for vt_data in vt_tray_raw:
        # Get K value: first try tray's k field, then lookup from K-profiles
        vt_k_value = vt_data.get("k")
        vt_cali_idx = vt_data.get("cali_idx")
        tray_id = int(vt_data.get("id", 254))
        if vt_k_value is None:
            # External holder: 254 is Ext-L, 255 Ext-R (a direct rack's 247-253
            # too); the resolver takes the stored index.
            vt_k_value = resolve_slot_k(vt_cali_idx, 255, external_slot_index(tray_id))

        # The external spool carries the same colour fields as an AMS tray —
        # BS parses them in both places, so a multi-colour spool on the
        # external holder is not a different case.
        cols, ctype = _tray_colours(vt_data, vt_data.get("tray_color"))
        trays.append(
            _status_tray(
                id=tray_id,
                # External slots are excluded from projection (spec §6.2), so
                # ``actual`` is always None here.
                tray_color=vt_data.get("tray_color"),
                tray_type=vt_data.get("tray_type"),
                cols=cols,
                ctype=ctype,
                tray_sub_brands=vt_data.get("tray_sub_brands"),
                tray_id_name=vt_data.get("tray_id_name"),
                tray_info_idx=vt_data.get("tray_info_idx"),
                remain=vt_data.get("remain", 0),
                remain_g=_tray_remain_g(vt_data),
                k=vt_k_value,
                cali_idx=vt_cali_idx,
                tag_uid=_tag_or_none(vt_data.get("tag_uid"), "0000000000000000"),
                tray_uuid=_tag_or_none(vt_data.get("tray_uuid"), "00000000000000000000000000000000"),
                nozzle_temp_min=vt_data.get("nozzle_temp_min"),
                nozzle_temp_max=vt_data.get("nozzle_temp_max"),
            )
        )
    return trays


def _direct_rack_status_fields(printer_id: int | None, layout: TrayLayout) -> dict:
    """``rack_slot_actions`` / ``rack_unload_all`` / ``filament_change`` of a direct rack's status; empty elsewhere."""
    if not layout.direct_rack or printer_id is None:
        return {"rack_slot_actions": [], "rack_unload_all": None, "filament_change": None}
    from backend.app.services import direct_rack_actions

    return direct_rack_actions.status_fields(printer_manager.get_client(printer_id))


def printer_state_to_dict(
    state: PrinterState,
    printer_id: int | None = None,
    model: str | None = None,
    drying_targets: dict[int, dict] | None = None,
    repeat_available: bool = False,
    layer_pair=None,
) -> dict:
    """Convert PrinterState to a JSON-serializable dict.

    Args:
        state: The printer state to convert
        printer_id: Optional printer ID for generating cover URLs
        model: Optional printer model for filtering unsupported features
        drying_targets: Optional per-AMS active-cycle params
            (``{ams_id: {"filament": str, "temp": int}}``) from the
            BambuMQTTClient cache so the badge can display "PETG @ 65°C".
    """
    from backend.app.services.layer_projection import resolve_layer_pair
    from backend.app.services.mqtt_recorder import mqtt_recorder
    from backend.app.services.pause_forecast import next_pause

    layer_pair = layer_pair or resolve_layer_pair(printer_manager, printer_id, state)
    raw_data = state.raw_data or {}
    # One serialiser for both payloads: see ``ams_units_for``.
    resolve_slot_k = build_slot_k_resolver(state)
    ams_units = [unit.model_dump() for unit in ams_units_for(state, printer_id, drying_targets, resolve_slot_k)]
    vt_tray = [tray.model_dump() for tray in vt_trays_for(state, resolve_slot_k)]

    # The state attribute first, as the REST shaper reads it: ``raw_data`` is
    # replaced during MQTT updates and the map is briefly missing from it.
    ams_extruder_map = state.ams_extruder_map or raw_data.get("ams_extruder_map", {})
    layout = TrayLayout.from_state(state, model)
    rack_status = _direct_rack_status_fields(printer_id, layout)

    # Filter out chamber temp for models that don't have a real sensor
    # P1P, P1S, A1, A1Mini report meaningless chamber_temper values
    temperatures = state.temperatures
    if not supports_chamber_temp(model):
        temperatures = {
            k: v for k, v in temperatures.items() if k not in ("chamber", "chamber_target", "chamber_heating")
        }

    result = {
        "connected": state.connected,
        "mqtt_recording": mqtt_recorder.is_recording(printer_id) if printer_id is not None else False,
        "mqtt_recording_bytes": mqtt_recorder.size_bytes(printer_id) if printer_id is not None else 0,
        "effective_model": effective_model_for_state(model, state),
        "state": state.state,
        "current_print": state.current_print,
        "subtask_name": state.subtask_name,
        "gcode_file": state.gcode_file,
        "progress": state.progress,
        "remaining_time": state.remaining_time,
        "layer_num": layer_pair.layer_num,
        "total_layers": layer_pair.total_layers,
        "total_layers_source": layer_pair.source,
        # The next slicer pause of the proven run, from memory; None when unknown.
        "next_pause": next_pause(printer_manager, printer_id),
        "temperatures": temperatures,
        # Same shape as the REST HMSErrorResponse — the HMS modal renders its
        # action buttons (and submits them with full_code/job_id) from whichever
        # payload arrived last. The WS dict used to drop these three fields, so
        # an open dialog lost its Done/Retry buttons on the first live push.
        "hms_errors": [
            {
                "code": e.code,
                "attr": e.attr,
                "module": e.module,
                "severity": e.severity,
                "actions": e.actions,
                "full_code": e.full_code,
                "job_id": e.job_id,
            }
            for e in (state.hms_errors or [])
        ],
        # Stack entries the operator hid on this printer (services/hms_mute) —
        # same shape, kept apart so the modal can list and un-hide them.
        "hms_muted": [
            {
                "code": e.code,
                "attr": e.attr,
                "module": e.module,
                "severity": e.severity,
                "actions": e.actions,
                "full_code": e.full_code,
                "job_id": e.job_id,
            }
            for e in (getattr(state, "hms_muted", None) or [])
        ],
        # Pause classification — populated by main._handle_pause_edge, cleared
        # by _handle_resume_edge. ``pause_reason`` is the normalised key
        # (user / filament_runout / door_open / presence_check /
        # file_pause_command / ai_first_layer_defect / ai_spaghetti /
        # foreign_object / plate_objects / hms_other / unknown) for routing /
        # filtering on the frontend; ``pause_reason_label`` is the
        # operator-facing copy (precise HMS description when available, else
        # generic PAUSE_REASON_LABELS entry); ``pause_started_at`` is the
        # epoch-seconds wall-clock at which the pause began so the live
        # counter ("Paused 14 min") survives an F5.
        "pause_reason": state.pause_reason,
        "pause_reason_label": state.pause_reason_label,
        "pause_started_at": state.pause_started_at,
        # AMS data for filament colors
        "ams": ams_units if ams_units else None,
        "vt_tray": vt_tray,
        # AMS status for filament change tracking
        "ams_status_main": state.ams_status_main,
        "ams_status_sub": state.ams_status_sub,
        "tray_now": state.tray_now,
        # Runout / filament-replacement guidance (upstream #2587). Only meaningful
        # while PAUSED — resolve the firmware's target/previous slot to a global
        # tray ID so the AMS graphic can highlight the slot the print now expects
        # and name the one that ran out. None when idle, not paused, or unresolvable.
        "expected_tray": (
            resolve_expected_tray(
                state.tray_tar,
                [(u["id"], u.get("is_ams_ht", False)) for u in ams_units],
                raw_data.get("mapping"),
                state.active_extruder,
                nozzle_wiring(state),
                layout,
            )
            if state.state == "PAUSE"
            else None
        ),
        "previous_tray": (
            resolve_expected_tray(
                state.tray_pre,
                [(u["id"], u.get("is_ams_ht", False)) for u in ams_units],
                raw_data.get("mapping"),
                state.active_extruder,
                nozzle_wiring(state),
                layout,
            )
            if state.state == "PAUSE"
            else None
        ),
        # A direct-connected nozzle rack (H3C, P3C): one toolhead, ``rack_size``
        # PrintTools with an external input each (utils/tray_ids.TrayLayout).
        "direct_rack": layout.direct_rack,
        "rack_size": layout.rack_size,
        # ``tray_now`` 255 is PrintTool 1's input (the toolhead's snow said so).
        "direct_rack_input_loaded": layout.main_input_loaded,
        # A direct rack: each tray's load / unload / RFID verdict and the running
        # filament change (``services/direct_rack_actions`` — the routes refuse by it).
        "rack_slot_actions": rack_status["rack_slot_actions"],
        # What an Unload all takes now, or why nothing (``direct_rack_actions.unload_all``).
        "rack_unload_all": rack_status["rack_unload_all"],
        "filament_change": rack_status["filament_change"],
        # AMS Filament Backup (auto_switch_filament): True/False/None (#1766)
        "ams_auto_switch_filament": state.ams_auto_switch_filament,
        # Firmware-reported backup groups (``filam_bak``); None is distinct
        # from an explicit empty group list.
        "ams_backup_groups": state.ams_backup_groups,
        # Per-AMS extruder map: {ams_id: extruder_id} where 0=right, 1=left
        "ams_extruder_map": ams_extruder_map,
        # Keep live FTS state in the same projection as REST.  The print modal
        # merges WebSocket payloads into its status cache, so omitting this made
        # a reconnect/removal look installed until a later REST refresh.
        "fila_switch": (
            {
                "installed": True,
                "in_slots": list(state.fila_switch.in_slots),
                "out_extruders": list(state.fila_switch.out_extruders),
                "stat": state.fila_switch.stat,
                "info": state.fila_switch.info,
                # BS DevFilaSwitch::IsReady — every AMS bound to an inlet. A load
                # cannot be routed until it is (utils/fila_switch).
                "ready": switch_ready(state),
            }
            if state.fila_switch.installed
            else None
        ),
        "fila_switch_pending_confirmation": getattr(state, "fts_pending_confirmation", False) is True,
        # Which switch inlet each AMS feeds (upstream 7a42e0a7). Always present so
        # a push that loses the switch clears the page's cached badges.
        "ams_switch_inlet": inlet_bindings(state),
        # Which slot each hotend is fed from (upstream 9500c046). Always present:
        # the page shallow-merges pushes, so an absent field would stay stale.
        "extruder_slots": extruder_slots_payload(state),
        # fun2 bits 21-22; the print dialog's inlet recommendation times the
        # current arrangement with it (BS ``get_filament_change_gap_time``).
        "ams_preload_version": state.ams_preload_version,
        # WiFi signal strength
        "wifi_signal": state.wifi_signal,
        "wired_network": state.wired_network,
        # Calibration stage tracking
        "stg_cur": state.stg_cur,
        "stg_cur_name": get_derived_status_name(state, model),
        # Printable objects count for skip objects feature
        "printable_objects_count": len(state.printable_objects),
        "skip_objects_supported": state.skip_objects_supported,
        # Fan speeds (0-100 percentage, None if not available)
        "cooling_fan_speed": state.cooling_fan_speed,
        "big_fan1_speed": state.big_fan1_speed,
        "big_fan2_speed": state.big_fan2_speed,
        "heatbreak_fan_speed": state.heatbreak_fan_speed,
        # Chamber light state
        "chamber_light": state.chamber_light,
        # Whether the printer has a light we can switch (a chamber_light node
        # in its lights_report). Gates the per-printer camera-light selector.
        "has_chamber_light": state.has_chamber_light,
        # The air duct, so a mode change lands on the card as soon as the
        # printer confirms it rather than at the next poll. ⚠️ A field the REST
        # status serves but this dict omits updates only by refetch — see L14 in
        # the printer-control registry for the eleven others still in that state.
        # The rest of what the card renders live. Each of these used to reach the
        # browser only on the next refetch, because this dict is a hand-kept
        # projection and they were never added to it — see L14 in the
        # printer-control registry, and the test that now fails on the next
        # omission.
        "firmware_consistency_request": state.firmware_consistency_request,
        "firmware_force_upgrade": state.firmware_force_upgrade,
        "speed_level": state.speed_level,
        "door_open": state.door_open,
        "sdcard": state.sdcard,
        "sdcard_state": state.sdcard_state,
        # One composed answer about storage, so the file browser's switcher and
        # the dispatcher's transport choice cannot drift apart. See
        # utils/printer_storage.py — it is the same discipline as
        # utils/timelapse.py::capability_for.
        "storage_capability": storage_capability_for(model, state),
        "store_to_sdcard": state.store_to_sdcard,
        "timelapse": state.timelapse,
        "ipcam": state.ipcam,
        "firmware_version": state.firmware_version,
        "stg": state.stg,
        "mc_print_sub_stage": state.mc_print_sub_stage,
        "last_ams_update": state.last_ams_update,
        # What the heaters will accept, so the UI can bound its inputs off the
        # same rule the backend clamps with instead of a second copy of it.
        "temperature_limits": {k: list(v) for k, v in limits_for(model, state).items()},
        # Which extruders report a hotend fitted. Absent = the machine cannot
        # tell, which is NOT the same as "none fitted" — see ``ext_has_nozzle``.
        "ext_has_nozzle": dict(state.ext_has_nozzle),
        "supports_chamber_heater": supports_chamber_heater(model),
        "axis_at_home": dict(state.axis_at_home),
        # Wording only — see ``PrinterStatus.is_bed_slinger``.
        "is_bed_slinger": is_bed_slinger(model),
        "ext_has_filament": dict(state.ext_has_filament),
        "timelapse_capability": timelapse_capability_for(model, state),
        "airduct_fans": [f.model_dump() for f in _airduct_fans(model, state)],
        # The EFFECTIVE mode, as the REST shaper sends (-1 for a printer that
        # reports no mode lists): the raw default 0 flipped the page's value
        # at the first push (tests/integration/test_ws_status_carries_rest_fields).
        "airduct_mode": airduct_mode_effective(state),
        "airduct_sub_mode": state.airduct_sub_mode,
        # Active extruder for dual-nozzle printers (0=right, 1=left)
        "active_extruder": state.active_extruder,
        # H2C nozzle rack (tool-changer dock positions)
        # Map raw MQTT field names (type/diameter) to schema names (nozzle_type/nozzle_diameter)
        "nozzle_rack": nozzle_rack_entries(state),
        # AMS drying support
        "supports_drying": supports_drying(model, state.firmware_version),
        "supports_drying_while_printing": supports_drying_while_printing(model, state.firmware_version),
        # AMS can dry but only from the printer's own screen (P1 series, #2533).
        "drying_screen_only": drying_screen_only(model),
        # 1-indexed plate number from the active print. Resolution order
        # (see resolve_plate_id docstring for the rationale): BamDude-dispatched
        # plate (when the subtask matches) → ``plate_N.gcode`` regex on
        # ``state.gcode_file``. The fallback covers firmware revisions
        # (P1S 01.10.00.00 etc.) that only echo the .3mf filename without the
        # plate path — without resolve_plate_id those installs always reported
        # plate 1 (#1166). Pushed via WebSocket so the printer card picks up
        # plate transitions in a multi-plate 3MF without waiting for the 30 s
        # REST poll (upstream #881 follow-up). ``current_archive_id`` rides
        # below, from the bound run in memory — never a DB lookup here.
        "current_plate_id": resolve_plate_id(state),
        # Queue plate-clear gate (#961): surfaces the same value the REST /status
        # route returns so frontend WS merge reflects transitions within ~100 ms
        # instead of waiting for the 30 s REST poll — without this the "Mark plate
        # as cleared" button appeared 30 s–5 min late (upstream #939 follow-up).
        # Sourced from the authoritative in-memory + DB-backed accessor on the
        # manager singleton, which mirrors print_queue.awaiting_plate_clear (m010).
        "awaiting_plate_clear": (
            printer_manager.is_awaiting_plate_clear(printer_id) if printer_id is not None else False
        ),
        # The BIQU Panda Breath bound to this printer (upstream #1466). Always present, None
        # without one, so a WebSocket merge drops a device that went away.
        "panda_breath": panda_breath_service.state_for_printer(printer_id),
        # A queue job's preheat / heat soak (upstream #3839). Always present, None outside the stage, so a
        # WebSocket merge drops a stage that ended.
        "queue_preheat": printer_manager.get_queue_preheat(printer_id) if printer_id is not None else None,
        # Whether Repeat has a finished row to re-arm — the card draws the
        # button only when this is True. A DB question, so the async callers
        # answer it (``plate_hold.repeat_available``) and hand it in here; the
        # same field the REST /status route returns, for the same reason
        # ``awaiting_plate_clear`` is here.
        "repeat_available": bool(repeat_available),
        # Fields a status read carried and a push did not (upstream cacaaf4da,
        # adapted): each kept its loaded value for the length of a print,
        # because every push postpones the page's fallback poll. All come from
        # memory. ``nozzles`` is what Configure Slot filters the K-profiles by
        # after a nozzle swap; ``macro_executing`` shows a macro the server
        # started; the air-duct pair arrives from the printer after connect.
        "nozzles": [
            {
                "nozzle_type": n.nozzle_type,
                "nozzle_flow": getattr(n, "nozzle_flow", ""),
                "nozzle_diameter": n.nozzle_diameter,
            }
            for n in (state.nozzles or [])
        ],
        "developer_mode": state.developer_mode,
        "macro_executing": state.macro_executing,
        "airduct_modes": sorted(state.airduct_modes or {}),
        "supports_cooling_filter": bool((state.print_option_support or {}).get("cooling_filter")),
    }
    # The two fields below are sent only when this process can answer from
    # memory; the page merges a push over the REST answer, so an ABSENT key
    # keeps what the status read resolved from the database.
    printing = state.state in _print_mapping.ACTIVE_STATES
    if not printing:
        result["ams_mapping"] = []
        result["current_archive_id"] = None
        result["current_run_listed"] = None
    else:
        # The trays the print was dispatched to, read off its session — never
        # the live ``mapping`` (see services/print_mapping_projection).
        session_mapping = _print_mapping.from_session(printer_id)
        if session_mapping is not None:
            result["ams_mapping"] = session_mapping
        if printer_id is not None:
            from backend.app.services.print_run_binding import current_print_run

            run = current_print_run(printer_manager, printer_id)
            if run is not None:
                result["current_archive_id"] = run.archive_id
                # In pair with the id: a calibration print's run is no archive entry (``archive_listing``).
                result["current_run_listed"] = run.listed
    # Add cover URL if there's an active print and printer_id is provided
    # Include PAUSE state so skip objects modal can show cover
    if printer_id and state.state in ("RUNNING", "PAUSE") and state.gcode_file:
        result["cover_url"] = f"/api/v1/printers/{printer_id}/camera-cover"
    else:
        result["cover_url"] = None
    return result


# Global printer manager instance
printer_manager = PrinterManager()


async def init_printer_connections(db: AsyncSession):
    """Initialize connections to all active printers."""
    result = await db.execute(select(Printer).where(Printer.is_active.is_(True)).where(Printer.archived.is_(False)))
    printers = result.scalars().all()

    for printer in printers:
        await printer_manager.connect_printer(printer)
