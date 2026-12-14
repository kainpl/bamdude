"""Preheat / heat-soak stage (upstream Bambuddy #1468).

Heats the bed — and, on supported printers, the chamber — and holds at
temperature *before* a queued print starts, giving engineering filaments the
heat-soak they need for adhesion and warp control. ``M191`` (wait-for-chamber)
is silently ignored by Bambu firmware, so the soak has to run at the
orchestration layer, on the idle printer, between FTP upload and ``start_print``.

**BamDude adaptation.** Upstream runs this as a method on its ``PrintScheduler``
(its dispatch layer). BamDude has a single dispatch layer — ``background_dispatch``
— and ``print_scheduler._start_print`` is only a thin wrapper, so the stage lives
here as a standalone coroutine that ``background_dispatch`` calls from both the
reprint and library-file paths. The per-item overrides arrive via the dispatch
``options`` dict (the same channel as ``bed_levelling`` / ``nozzle_offset_cali``)
rather than off a live ORM row. The wait and soak loops are cancel-aware (BamDude
dispatch supports mid-flight cancel — a 20-minute radiant soak must abort cleanly)
via an optional ``cancel_check`` callback that raises when a cancel is requested.

Resolution order:
  1. ``preheat_override`` ('off' skips; 'inherit' → global ``preheat_enabled``;
     'on' forces the stage on even when the global is off).
  2. Chamber target — explicit per-item override if non-null; else the max of
     ``preheat_filament_targets[normalize(material)]`` across the feeds the job's
     ``ams_mapping`` names (every AMS slot when it names none). A PA+PLA print
     picks PA's 50 — the requirement of a filament the print USES is binding; an
     ASA merely parked in the AMS is not (upstream #2886).
     A 0 out of the filament map SKIPS THE WHOLE STAGE (upstream #3041): nothing
     wants a chamber, the soak has nothing to condition, and heating the bed here
     only delays the upload the print's own G-code would overlap. The airduct
     flap is still put back to cooling. An explicit per-item 0 ("bed and soak, no
     chamber") and a per-item 'on' keep the bed phase + soak.
  3. Three hardware tiers branch the wait:
     - Chamber heater (H2C/H2D/H2D Pro/H2S/X2D/X1E/H3C → ``supports_chamber_heater``):
       ``set_ctt`` to target, then wait for the chamber sensor to reach it (or timeout).
     - Chamber sensor only (X1C/P2S/P3C → ``supports_chamber_temp`` ∧ ¬heater): no setpoint,
       wait for radiant bed warm-up to raise the sensor OR fall through on timeout.
     - No chamber sensor (P1S/P1P/A1/A1 Mini): bed only, hold for the soak timer.
  4. Airduct flap (H2C/H2D/H2D Pro/H2S/X2D/P2S → ``supports_airduct``) is flipped to
     match the target — heating when chamber_target > 0, cooling otherwise — before
     the setpoint, since Bambu firmware does NOT auto-switch the flap and the default cooling
     mode vents the chamber and fights the heater. Idempotent (skipped when already there).

Best-effort throughout: printer drops, a set_ctt / set_airduct that does not go out,
missing bed temperature all log and return cleanly, and the normal upload + start path
runs after. Two things propagate: ``cancel_check``, and ``ChamberHeatRefused`` when the
printer answers the chamber setpoint with errno -2 (low-temperature filament loaded) —
it would never heat, and its own M191 is refused the same way, so the print fails
with the reason instead of starting cold.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from backend.app.services import chamber_history
from backend.app.services.printer_manager import (
    printer_manager,
    supports_airduct,
    supports_chamber_heater,
    supports_chamber_temp,
)
from backend.app.utils.material_keys import resolve_material_key

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.app.models.archive import PrintArchive
    from backend.app.models.printer import Printer

logger = logging.getLogger(__name__)

# Bundled defaults for preheat_filament_targets (#1468). Values are the chamber-
# temperature recommendations BambuStudio ships for the matching filament profile;
# users can override the whole map via Settings → Printing → Preheat & Heat Soak.
# "default" applies when a loaded tray's normalised type isn't in the map (rare —
# Bambu RFID-tagged spools always carry a known type). Mirrors the frontend
# DEFAULT_PREHEAT_FILAMENT_TARGETS in utils/preheatFilamentTargets.ts.
DEFAULT_PREHEAT_FILAMENT_TARGETS: dict[str, int] = {
    "PLA": 0,
    "PETG": 0,
    "PETG-CF": 40,
    "ABS": 45,
    "ASA": 45,
    "PA": 50,
    "PA-CF": 55,
    "PC": 50,
    "PC-FR": 50,
    "TPU": 0,
    "PVA": 0,
    "default": 0,
}

# Wait-loop tuning.
_BED_TOLERANCE = 2.0  # °C — floating-point + heater hysteresis slack
_CHAMBER_TOLERANCE = 2.0
_POLL_INTERVAL = 3.0  # seconds — frequent enough for responsive logging + cancel
# X2D firmware drops a bed/chamber setpoint 300 s after it is CHANGED when no print is
# running (hardware, 2026-11-10: both targets go to 0 exactly 300 s after the last
# change, with no command on the request topic). Re-sending the same value does not
# restart that timer; a different value does. A chamber ramp plus the soak outlasts
# 300 s, so refresh every minute, alternating the setpoint by 1 °C.
_REFRESH_INTERVAL = 60.0  # seconds — well inside the 300 s expiry

# The printer's answer to ``set_ctt`` (``bambu_mqtt._handle_set_ctt_reply``): -2 means
# it refused because low-temperature filament (PLA/PETG/TPU) is loaded anywhere on it.
_CHAMBER_REFUSED_ERRNO = -2


class ChamberHeatRefused(Exception):
    """The printer refused to heat the chamber for this print.

    Raised, not logged: before this, the stage waited out ``max_wait`` on a chamber
    that would never heat, then started the print cold, and the print's own M191
    was refused the same way (X2D, 2026-12-07, PETG left in an AMS slot)."""


def _raise_if_chamber_refused(printer: Printer, chamber_target: int) -> None:
    state = printer_manager.get_status(printer.id)
    temps = (state.temperatures or {}) if state is not None else {}
    if temps.get("_chamber_set_errno") == _CHAMBER_REFUSED_ERRNO:
        name = getattr(printer, "name", None) or f"printer {printer.id}"
        raise ChamberHeatRefused(
            f"{name} refused to heat the chamber to {chamber_target}°C: low-temperature filament "
            "(PLA/PETG/TPU) is loaded. Unload it or mark the slot empty, then resend."
        )


def _refresh_targets(printer_id: int, bed_target: int, chamber_target: int, count: int) -> None:
    """Re-publish the setpoints. Odd ``count`` sends 1 °C below target, even sends the target.

    ``chamber_target`` 0 means no chamber phase. The client is looked up on every refresh:
    a reconnect replaces it, and the retired one only answers "not connected", so a
    client captured at the start of the stage would let the setpoints expire again.
    """
    client = printer_manager.get_client(printer_id)
    if client is None:
        logger.debug("Preheat setpoint refresh skipped on printer %s — client unavailable", printer_id)
        return
    dip = count % 2
    try:
        client.set_bed_temperature(bed_target - dip)
        if chamber_target > 0:
            client.set_chamber_temperature(chamber_target - dip)
    except Exception:  # noqa: BLE001 — best-effort, the next refresh retries
        logger.debug("Preheat setpoint refresh failed on printer %s", printer_id, exc_info=True)


# Bed temperature used to drive the chamber when the file names none of its
# own. The bed is the chamber's heating element on these machines, so this is a
# chamber setting wearing a bed's clothes — it is not a print surface
# temperature and never reaches the print, which issues its own M140/M190 at
# start. 90 °C is high enough to move an enclosed chamber in reasonable time and
# is also the threshold aftermarket bed-linked chamber heaters switch on at.
_CHAMBER_HEATING_BED_FLOOR = 90

# What preheat actually published, per printer: a subset of
# {"bed", "chamber", "airduct"}.
#
# ⚠️ A dispatch that dies after this stage — a failed upload, a stopped item, an
# exception — used to leave the machine heating for a print that was never going
# to happen. Nothing switched the heaters off, because nothing knew they were
# on. Recorded here and unwound by :func:`rollback`; cleared by the caller once
# the print has actually started, at which point the print owns the heaters.
_pinned: dict[int, set[str]] = {}


def rollback(printer_id: int) -> None:
    """Undo the heating preheat asked for, when the print is not going to run.

    ⚠️ Best-effort and never raises: this runs on the failure path, often inside
    an ``except``/``finally``, and an exception here would mask the real one.
    """
    pinned = _pinned.pop(printer_id, set())
    if not pinned:
        return
    client = printer_manager.get_client(printer_id)
    if client is None:
        logger.warning("Preheat rollback skipped on printer %s - no client to send it to", printer_id)
        return
    for what in sorted(pinned):
        try:
            if what == "bed":
                client.set_bed_temperature(0)
            elif what == "chamber":
                client.set_chamber_temperature(0)
            elif what == "airduct":
                client.set_airduct_mode("cooling")
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("Preheat rollback of %s failed on printer %s: %s", what, printer_id, exc)
    logger.info("Preheat rollback on printer %s - undid %s", printer_id, ", ".join(sorted(pinned)))


def clear_pin(printer_id: int) -> None:
    """Forget what preheat sent — the print has started and owns the heaters now."""
    _pinned.pop(printer_id, None)


def pinned(printer_id: int) -> list[str] | None:
    """Read-only: what preheat sent and nothing has unwound yet -- a record, not a measured heater."""
    what = _pinned.get(printer_id)
    return sorted(what) if what else None


# The queue jobs whose stage is running now (queue item id -> printer id), and those a person asked to start
# now (upstream #3839). In memory: the stage is a coroutine of this process, and a restart ends it anyway.
_heating: dict[int, int] = {}
_start_now: set[int] = set()


def request_start_now(queue_item_id: int) -> bool:
    """End this job's preheat or heat soak at the next poll and let its dispatch go on (upstream #3839).

    False when the job is not heating: the stage has just ended, or never ran for it, so a late press
    changes nothing.
    """
    if queue_item_id not in _heating:
        return False
    _start_now.add(queue_item_id)
    return True


def _asked_to_start(queue_item_id: int | None) -> bool:
    return queue_item_id is not None and queue_item_id in _start_now


async def _show(printer_id: int, info: dict | None) -> None:
    """The stage on the printer's status -- the card, the queue row and the Cam Wall. Never raises."""
    try:
        await printer_manager.publish_queue_preheat(printer_id, info)
    except Exception:  # noqa: BLE001 -- a display; the stage goes on without it
        logger.debug("Could not publish the preheat stage of printer %s", printer_id, exc_info=True)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


async def _get_setting_str(db: AsyncSession, key: str) -> str | None:
    """Read a raw settings value. Lazy import of ``get_setting`` mirrors the rest of
    background_dispatch — the settings route pulls in schemas that would otherwise
    create an import cycle at module load."""
    from backend.app.api.routes.settings import get_setting

    return await get_setting(db, key)


async def _get_bool_setting(db: AsyncSession, key: str, default: bool) -> bool:
    raw = await _get_setting_str(db, key)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() == "true"


async def _get_int_setting(db: AsyncSession, key: str, default: int) -> int:
    raw = await _get_setting_str(db, key)
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    return default


async def _get_preheat_filament_targets(db: AsyncSession) -> dict[str, int]:
    """Parse the user-configured filament→chamber-target map, falling back to the
    bundled defaults on missing / malformed JSON. Keys are uppercased and the
    'DEFAULT' fallback is always present so the resolution loop can index it."""
    raw = await _get_setting_str(db, "preheat_filament_targets")
    if not raw:
        return {k.upper(): v for k, v in DEFAULT_PREHEAT_FILAMENT_TARGETS.items()}
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("not an object")
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("preheat_filament_targets unparseable, using defaults: %s", exc)
        return {k.upper(): v for k, v in DEFAULT_PREHEAT_FILAMENT_TARGETS.items()}
    out: dict[str, int] = {}
    for key, value in parsed.items():
        try:
            out[str(key).upper()] = int(value)
        except (TypeError, ValueError):
            continue
    if "DEFAULT" not in out:
        out["DEFAULT"] = DEFAULT_PREHEAT_FILAMENT_TARGETS["default"]
    return out


def _normalize_filament_type(tray_type: str) -> str:
    """Reduce a printer-reported tray_type to a preset-lookup key. Mirrors the
    drying-preset normalisation (split-at-space, upper-case): "PLA Basic" → "PLA",
    "PA-CF" stays "PA-CF" (no space to split on)."""
    return tray_type.split()[0].upper() if tray_type else ""


def _target_for_type(material: str | None, targets: dict[str, int]) -> int:
    """The per-filament chamber target of one feed's material; 0 for a feed reporting none."""
    normalised = _normalize_filament_type(material or "")
    if not normalised:
        return 0
    # A filled or foamed variant with no row of its own wants its base
    # material's chamber: ASA-GF is ASA and needs ASA's 45 °C, not the 0 an
    # unknown type falls to. The full type is tried first, so PETG-CF and PA-CF
    # keep their own hotter rows (upstream #2902); the polyamide spellings
    # (PA6, PAHT, PPA …) read the PA row through the shared alias map (#3067).
    key = resolve_material_key(material, targets)
    if key is None or key == "DEFAULT":
        return targets.get("DEFAULT", 0)
    return targets[key]


def _used_source_ids(ams_mapping: Any) -> set[int] | None:
    """The feed sources this print loads, or None when the job states none.

    ``ams_mapping`` is the array the print command carries — position = the
    plate's filament, value = the feed's global id (``ams*4+tray``, the unit id
    for an AMS-HT, 254/255 for an external feed), ``-1`` for a filament the plate
    does not use. None means "no usable statement": no mapping, junk, or one that
    names no feed at all — and the caller must then read every AMS feed, not none,
    or a print that needs the chamber would silently skip it.
    """
    mapping = ams_mapping
    if isinstance(mapping, str):
        try:
            mapping = json.loads(mapping)
        except ValueError:
            return None
    if not isinstance(mapping, list):
        return None
    used = {v for v in mapping if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
    return used or None


def _derive_chamber_target(printer: Printer, targets: dict[str, int], ams_mapping: Any = None) -> int:
    """Max chamber target across the feeds THIS print loads (upstream #2886).

    The whole AMS used to be scanned, so one ASA spool parked beside the PLA put
    a 45 °C chamber — and on a printer that cannot reach it, the entire max-wait
    plus soak — in front of every PLA job on that machine. The job's
    ``ams_mapping`` (the routing plan's, the one ``start_print`` sends) names
    the feeds it uses, and only those count; an external feed it names counts
    too. Without a usable mapping every AMS feed counts, as before, and the
    external one stays out.

    Reads the printer's feed snapshot — the ids the routing plan was made of, and
    the SPOOL's material where a slot is advertised under another profile
    (``ams_advertised_overlay``). Returns 0 when nothing considered maps above
    0 — the chamber phase then short-circuits.
    """
    snapshot = printer_manager.get_feed_snapshot(printer.id)
    used = _used_source_ids(ams_mapping)
    best = 0
    for source in snapshot.sources:
        if (source.kind != "ams") if used is None else (source.id not in used):
            continue
        best = max(best, _target_for_type(source.material, targets))
    return best


async def planned_stage_seconds(db: AsyncSession, *, override: str = "inherit") -> int:
    """Worst case wall-clock this stage puts between the archive row and ``start_print``.

    Lives here rather than at the caller because it is the same two settings the
    stage itself reads, and a third phase added later must not have to be
    remembered in two files.

    ⚠️ **Both halves, not just the soak.** ``preheat_max_wait_seconds`` (900)
    dwarfs ``preheat_soak_seconds`` (300), and it is not an error path: on a
    printer with a chamber sensor but no heater (X1C, P2S) the chamber is warmed
    radiantly by the bed, which the docstring above measures at 15–30 minutes, so
    the wait routinely runs to its limit. Sizing anything off the soak alone
    would be off by the larger term.

    Returns 0 when the stage will not run — the caller can add this
    unconditionally.
    """
    override = (override or "inherit").lower()
    if override == "off":
        return 0
    if override != "on" and not await _get_bool_setting(db, "preheat_enabled", default=False):
        return 0
    return await _get_int_setting(db, "preheat_max_wait_seconds", default=900) + await _get_int_setting(
        db, "preheat_soak_seconds", default=300
    )


def _flap_to_cooling(printer: Printer) -> None:
    """Put the airduct flap back to cooling for a print that wants no chamber heat.

    The full stage does this on its way through; the skip never reaches that
    code, and an H2D left sealed in heating mode by the ABS job before would
    cook the PLA that follows. One idempotent command, no waiting, and nothing
    for ``rollback`` to undo — cooling is where the flap belongs either way.
    Best-effort like the rest of the stage.
    """
    if not supports_airduct(printer.model or ""):
        return
    state = printer_manager.get_status(printer.id)
    if state is not None and getattr(state, "airduct_mode", None) == 0:
        return
    client = printer_manager.get_client(printer.id)
    if client is None:
        return
    try:
        client.set_airduct_mode("cooling")
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning("Preheat-skip airduct cooling failed on printer %s: %s", printer.id, exc)


async def preheat_and_soak(
    db: AsyncSession,
    printer: Printer,
    archive: PrintArchive | None,
    *,
    options: dict[str, Any] | None = None,
    cancel_check: Callable[[], None] | None = None,
    on_heating: Callable[[], Awaitable[None]] | None = None,
    queue_item_id: int | None = None,
    owner_id: int | None = None,
) -> dict | None:
    """Run the preheat + heat-soak stage on the idle printer (see module docstring).

    ``options`` carries the per-item ``preheat_override`` /
    ``preheat_chamber_target_override`` (populated by ``print_scheduler._start_print``).
    ``cancel_check`` — if given — is called each poll iteration and raises to abort a
    long wait/soak when the dispatch is cancelled; that exception is allowed to
    propagate, as is ``ChamberHeatRefused`` when the printer refuses the chamber
    setpoint (everything else is swallowed).

    While the wait and the soak run, the stage is on the printer's status (``queue_preheat``,
    upstream #3839): ``queue_item_id`` names the job for its queue row and for Start now
    (:func:`request_start_now`), ``owner_id`` is its owner for the button. Returns the
    preheat note when the wait ran out before the targets -- the print's archive keeps it --
    else None."""
    from backend.app.services.farm_startup_guard import farm_startup_guard

    farm_startup_guard.require()
    opts = options or {}
    override = str(opts.get("preheat_override") or "inherit").lower()
    if override == "off":
        return None
    if override == "inherit":
        if not await _get_bool_setting(db, "preheat_enabled", default=False):
            return None
    # override == "on" forces the stage on regardless of the global setting.

    max_wait = await _get_int_setting(db, "preheat_max_wait_seconds", default=900)
    soak_seconds = await _get_int_setting(db, "preheat_soak_seconds", default=300)

    # Chamber target: explicit per-item override wins; explicit 0 means "no chamber
    # even if the filament wants it"; otherwise derive from the filaments this
    # print loads (the job's ams_mapping, put in the options by the routing plan).
    explicit_target = opts.get("preheat_chamber_target_override")
    if explicit_target is not None and explicit_target > 0:
        chamber_target = int(explicit_target)
        chamber_source = "item-override"
    elif explicit_target == 0:
        chamber_target = 0
        chamber_source = "item-override-zero"
    else:
        targets = await _get_preheat_filament_targets(db)
        chamber_target = _derive_chamber_target(printer, targets, opts.get("ams_mapping"))
        chamber_source = "filament-map"

    # Nothing to preheat FOR (upstream #3041; audit D8 — the owner's ruling: a
    # defect, not the documented behaviour it used to be). A 0 out of the
    # filament map means the filaments this print uses want no chamber, and
    # running the stage anyway heated the bed, waited for it and held the full
    # soak: five to seven minutes on every PLA print, bought nothing — the
    # print's own G-code heats the bed the moment it starts, so this only moved
    # that warm-up ahead of the upload instead of overlapping it.
    #
    # An explicit request still runs the stage: a typed chamber target of 0
    # ("bed and soak, no chamber") and a per-print 'on'. Only the automatic
    # path — the global toggle plus the filament map — short-circuits here.
    if chamber_target <= 0 and chamber_source == "filament-map" and override != "on":
        logger.info(
            "Preheat skipped on printer %s — the filaments this print uses want no chamber, nothing to soak for "
            "(override=%s model=%s)",
            printer.id,
            override,
            printer.model or "",
        )
        _flap_to_cooling(printer)
        return None

    bed_target = int(archive.bed_temperature) if archive and archive.bed_temperature else 0
    if bed_target <= 0:
        # ⚠️ A print that WANTS a chamber must not be skipped for want of a bed
        # temperature. Orca-exported 3MFs routinely carry no bed value, and
        # skipping meant those prints started with a cold chamber — the exact
        # thing this stage exists to prevent. The bed is the chamber's heating
        # element on these machines, so it gets the floor below.
        #
        # A parsed bed temperature still wins, and a print with NO chamber
        # requirement is still skipped: no bed temperature is invented for the
        # print's own sake. Preheat's bed target is transient regardless — the
        # print's own gcode issues its M140/M190 at start.
        if chamber_target <= 0:
            logger.info("Preheat skipped for printer %s — archive has no bed_temperature metadata", printer.id)
            return None
        bed_target = _CHAMBER_HEATING_BED_FLOOR
        logger.info(
            "Preheat on printer %s — no bed_temperature in the file, heating the bed to %d°C to drive the "
            "chamber to %d°C",
            printer.id,
            bed_target,
            chamber_target,
        )

    client = printer_manager.get_client(printer.id)
    if client is None:
        logger.warning("Preheat skipped for printer %s — client unavailable", printer.id)
        return None

    model = printer.model or ""
    has_heater = supports_chamber_heater(model)
    has_sensor = supports_chamber_temp(model)
    do_chamber = chamber_target > 0 and (has_heater or has_sensor)

    logger.info(
        "Preheat starting on printer %s — bed=%d°C chamber_target=%d°C (source=%s override=%s "
        "model=%s heater=%s sensor=%s) max_wait=%ds soak=%ds",
        printer.id,
        bed_target,
        chamber_target if do_chamber else 0,
        chamber_source,
        override,
        model,
        has_heater,
        has_sensor,
        max_wait,
        soak_seconds,
    )

    try:
        client.set_bed_temperature(bed_target)
        _pinned.setdefault(printer.id, set()).add("bed")
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning("Preheat bed M140 failed on printer %s: %s", printer.id, exc)
        return None

    if on_heating:
        try:
            await on_heating()
        except Exception:
            # An observer must never abort dispatch after heaters are enabled.
            logger.debug("Could not publish preheat phase", exc_info=True)

    # Airduct flap: flip to heating before the setpoint when the preheat wants chamber heat,
    # back to cooling otherwise (a PLA-only print on an H2D that previously ran ABS
    # would else stay sealed in heating mode). Idempotent via the current-state read.
    if supports_airduct(model):
        desired_airduct = "heating" if chamber_target > 0 else "cooling"
        desired_id = 1 if desired_airduct == "heating" else 0
        current_state = printer_manager.get_status(printer.id)
        current_airduct = getattr(current_state, "airduct_mode", None) if current_state else None
        if current_airduct != desired_id:
            try:
                client.set_airduct_mode(desired_airduct)
                if desired_airduct == "heating":
                    # Only the heating flip is ours to undo — putting the flap
                    # back to cooling IS the rollback, so recording a cooling
                    # set would make the rollback a no-op that looks done.
                    _pinned.setdefault(printer.id, set()).add("airduct")
            except Exception as exc:  # noqa: BLE001 — best-effort
                logger.warning("Preheat airduct %s mode failed on printer %s: %s", desired_airduct, printer.id, exc)

    if do_chamber and has_heater:
        # A refusal recorded for an earlier setpoint must not fail this one; the
        # reply to the command below records it afresh.
        state = printer_manager.get_status(printer.id)
        if state is not None and state.temperatures:
            state.temperatures.pop("_chamber_set_errno", None)
        try:
            client.set_chamber_temperature(chamber_target)
            _pinned.setdefault(printer.id, set()).add("chamber")
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning("Preheat chamber set_ctt failed on printer %s: %s", printer.id, exc)

    # Release the pooled DB connection before the (potentially many-minute)
    # heat-soak wait below (#2572). Every setting this stage needs was read
    # above; the wait/soak loop only polls printer_manager state and sleeps — it
    # never touches the DB. Without this the caller's transaction sat "idle in
    # transaction" for the whole soak, pinning one pooled connection per
    # preheating printer. ``printer`` and ``archive`` below are deliberately a
    # dispatch-start snapshot; callers must re-read any state that controls a
    # later decision (the dispatch runner's final routing-claim check does).
    # There are no pending writes to lose here.
    await db.commit()

    # The stage on the printer's status from here to its end (upstream #3839): the card, the queue row
    # and the Cam Wall show the heating, then the soak and its time left, and Start now can end it.
    chamber_shown = chamber_target if do_chamber else 0
    started = datetime.now(timezone.utc)
    info: dict[str, Any] = {
        "queue_item_id": queue_item_id,
        "created_by_id": owner_id,
        "stage": "preheat",
        "bed_target": bed_target,
        "chamber_target": chamber_shown,
        "chamber_measured": bool(do_chamber and has_sensor),
        "started_at": _iso(started),
        "wait_ends_at": _iso(started + timedelta(seconds=max_wait)),
        "soak_seconds": soak_seconds,
        "soak_ends_at": None,
        "timed_out": False,
        "bed_reached": None,
        "chamber_reached": None,
    }
    if queue_item_id is not None:
        _heating[queue_item_id] = printer.id
    await _show(printer.id, info)
    note: dict | None = None
    try:
        # Wait for convergence. Bed warm-up is fast; chamber via set_ctt a few minutes;
        # chamber via bed radiation can take 20+. "Converged" = bed reached target AND
        # (no chamber phase, no sensor, or sensor reached target).
        deadline = asyncio.get_event_loop().time() + max_wait
        refresh_chamber = chamber_target if do_chamber and has_heater else 0
        since_refresh = 0.0
        refreshes = 0
        started_now = False
        while True:
            if cancel_check is not None:
                cancel_check()
            if refresh_chamber:
                _raise_if_chamber_refused(printer, chamber_target)
            if _asked_to_start(queue_item_id):
                logger.info("Preheat on printer %s ended by Start now while heating", printer.id)
                started_now = True
                break
            state = printer_manager.get_status(printer.id)
            if state is None:
                logger.warning("Preheat lost state during wait on printer %s", printer.id)
                break

            temps = state.temperatures or {}
            bed_now = float(temps.get("bed", 0) or 0)
            chamber_now = float(temps.get("chamber", 0) or 0)
            bed_ok = bed_now >= bed_target - _BED_TOLERANCE

            if not do_chamber:
                chamber_ok = True  # phase disabled or model has neither sensor nor heater
            elif not has_sensor:
                chamber_ok = True  # P1S etc — can't read, rely on the soak timer
            else:
                chamber_ok = chamber_now >= chamber_target - _CHAMBER_TOLERANCE

            if bed_ok and chamber_ok:
                logger.info(
                    "Preheat target reached on printer %s (bed=%.1f chamber=%.1f) — entering soak",
                    printer.id,
                    bed_now,
                    chamber_now,
                )
                break

            if asyncio.get_event_loop().time() >= deadline:
                logger.info(
                    "Preheat max_wait reached on printer %s (bed=%.1f/%d chamber=%.1f/%d) — falling through to soak",
                    printer.id,
                    bed_now,
                    bed_target,
                    chamber_now,
                    chamber_shown,
                )
                # The print goes short of its targets: shown through the soak, kept on the print's archive.
                measured_chamber = round(chamber_now, 1) if do_chamber and has_sensor else None
                note = {
                    "kind": "max_wait",
                    "waited_seconds": int(max_wait),
                    "bed": round(bed_now, 1),
                    "bed_target": bed_target,
                    "chamber": measured_chamber,
                    "chamber_target": chamber_shown,
                }
                info = {**info, "timed_out": True, "bed_reached": note["bed"], "chamber_reached": measured_chamber}
                break

            await asyncio.sleep(_POLL_INTERVAL)
            since_refresh += _POLL_INTERVAL
            if since_refresh >= _REFRESH_INTERVAL:
                refreshes += 1
                _refresh_targets(printer.id, bed_target, refresh_chamber, refreshes)
                since_refresh = 0.0

        # Credit the soak the chamber has already had. Back-to-back prints in a
        # chamber-heated material used to pay a full soak from a chamber that never
        # cooled; ``chamber_history`` knows how long it has been at temperature.
        #
        # ⚠️ Only when there is a sensor to have watched it. On a model that cannot
        # read its chamber the soak IS the measurement, and crediting against a
        # reading nobody took would start the print cold.
        if do_chamber and has_sensor and soak_seconds > 0 and not started_now:
            credited = chamber_history.soak_remaining(printer.id, float(chamber_target), soak_seconds)
            if credited < soak_seconds:
                logger.info(
                    "Preheat soak on printer %s shortened %ds → %ds — the chamber has already been at %d°C",
                    printer.id,
                    soak_seconds,
                    credited,
                    chamber_target,
                )
            soak_seconds = credited

        # Soak — chunked so a cancel aborts within one poll interval instead of after
        # the full hold. Start now ends it the same way.
        if soak_seconds > 0 and not started_now:
            logger.info("Preheat soak on printer %s — holding for %ds", printer.id, soak_seconds)
            soak_start = datetime.now(timezone.utc)
            info = {
                **info,
                "stage": "soak",
                "soak_seconds": soak_seconds,
                "soak_ends_at": _iso(soak_start + timedelta(seconds=soak_seconds)),
            }
            await _show(printer.id, info)
            remaining = float(soak_seconds)
            while remaining > 0:
                if cancel_check is not None:
                    cancel_check()
                if refresh_chamber:
                    _raise_if_chamber_refused(printer, chamber_target)
                if _asked_to_start(queue_item_id):
                    logger.info("Preheat soak on printer %s ended by Start now", printer.id)
                    break
                chunk = min(_POLL_INTERVAL, remaining)
                await asyncio.sleep(chunk)
                remaining -= chunk
                since_refresh += chunk
                if since_refresh >= _REFRESH_INTERVAL:
                    refreshes += 1
                    _refresh_targets(printer.id, bed_target, refresh_chamber, refreshes)
                    since_refresh = 0.0

        # The last refresh may have been a dip: never hand the print a setpoint 1 °C under
        # its target. The exact value is a change too, so it restarts the expiry as well.
        if refreshes % 2:
            _refresh_targets(printer.id, bed_target, refresh_chamber, refreshes + 1)
    finally:
        if queue_item_id is not None:
            _heating.pop(queue_item_id, None)
            _start_now.discard(queue_item_id)
        await _show(printer.id, None)

    logger.info("Preheat complete on printer %s — proceeding to start", printer.id)
    return note
