"""Manager for smart plug automation and delayed turn-off."""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.tasks import spawn_background_task
from backend.app.services.farm_startup_guard import farm_startup_guard
from backend.app.services.homeassistant import homeassistant_service
from backend.app.services.mqtt_smart_plug import mqtt_smart_plug_service
from backend.app.services.printer_manager import printer_manager
from backend.app.services.rest_smart_plug import rest_smart_plug_service
from backend.app.services.tasmota import tasmota_service

if TYPE_CHECKING:
    from backend.app.models.smart_plug import SmartPlug

logger = logging.getLogger(__name__)


def _reading(energy: dict, key: str) -> float | None:
    """A figure of an energy reading for the relay: ``None`` when the plug does not report it.

    A plug without a counter used to be published as 0 kWh, which a subscriber reads as a counter
    that was reset.
    """
    value = energy.get(key)
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


async def _switched(plug_id: int, on: bool) -> None:
    """Tell the MQTT relay that this plug was switched (see ``on_smart_plug_switched``)."""
    from backend.app.services.mqtt_relay import mqtt_relay

    await mqtt_relay.on_smart_plug_switched(plug_id, on)


def _cooled_down(temps: dict, temp_source: str, nozzle_threshold: int, bed_threshold: int) -> tuple[bool, str]:
    """Whether a temperature-based auto-off may switch off, and what was read.

    ``temp_source`` picks what must be below its threshold (upstream #3464): the
    hottest nozzle (the H2 series has two) or the bed. A reading the printer
    hasn't reported counts as hot, so it keeps the plug on. Any other value
    waits for the nozzle, as temperature mode did before.
    """
    if temp_source == "bed":
        bed_temp = temps.get("bed", 999)
        return bed_temp < bed_threshold, f"bed={bed_temp}°C (threshold {bed_threshold}°C)"

    nozzle_temp = temps.get("nozzle", 999)
    nozzle_2_temp = temps.get("nozzle_2")
    if nozzle_2_temp is not None:
        reading = f"nozzle1={nozzle_temp}°C, nozzle2={nozzle_2_temp}°C"
        nozzle_temp = max(nozzle_temp, nozzle_2_temp)
    else:
        reading = f"nozzle={nozzle_temp}°C"
    return nozzle_temp < nozzle_threshold, f"{reading} (threshold {nozzle_threshold}°C)"


# How often a postponed auto-off looks whether drying is over (upstream #3660),
# how long it waits for a printer that has not reported yet (just after a
# restart) before switching off without knowing, and how long past the
# countdown it last showed a cycle (seen by the wait, or by the printer's last
# report when the wait begins out of sight) is still waited for while the
# printer is out of sight – unless BamDude switched it off.
_DRYING_POLL_SECONDS = 30
_DRYING_UNKNOWN_WAIT_SECONDS = 120
_DRYING_UNSEEN_SLACK_SECONDS = 300


def _printer_drying(printer_id: int) -> int | None:
    """How many more minutes an AMS on this printer may dry (upstream #3660); None while the printer is out of sight.

    0 when no unit dries, at least 1 while a cycle runs (its cooling phase
    reads 0 minutes left), so the answer is true exactly when something dries.
    From the printer's own report, so a cycle started on the printer or in
    Bambu Handy counts as much as one BamDude started. A parked timer is not
    drying (``utils/ams_drying.is_drying_active``).
    """
    status = printer_manager.get_status(printer_id)
    if status is None or not status.connected or not status.raw_data:
        return None
    return _drying_minutes(status.raw_data.get("ams"))


def _drying_minutes(units: object) -> int:
    """How many more minutes the reported AMS units may dry: 0 when none does, at least 1 while one does."""
    from backend.app.utils.ams_drying import is_drying_active

    left = 0
    for unit in units if isinstance(units, list) else []:
        if not is_drying_active(unit):
            continue
        try:
            minutes = int(unit.get("dry_time") or 0)
        except (TypeError, ValueError):
            minutes = 0
        left = max(left, minutes, 1)
    return left


def _unseen_drying_seconds(printer_id: int) -> int:
    """How long the cycle an out-of-sight printer last showed may still run, plus the slack, in seconds.

    For a wait whose first look finds the printer already out of sight (a
    Wi-Fi drop just before the print ended): the countdown of its last report,
    still held by its client, counted from when that report arrived
    (``PrinterState.last_ams_update``). 0 when that report showed no cycle,
    or when the printer has not reported since BamDude started.
    """
    state, _received_at, _stale = printer_manager.peek_status(printer_id)
    raw = getattr(state, "raw_data", None)
    if not isinstance(raw, dict):
        return 0
    minutes = _drying_minutes(raw.get("ams"))
    seen_at = getattr(state, "last_ams_update", 0.0) or 0.0
    if not minutes or seen_at <= 0:
        return 0
    age = max(0, int(time.time() - seen_at))
    return max(0, minutes * 60 + _DRYING_UNSEEN_SLACK_SECONDS - age)


def _after_drying_seconds(plug) -> int:
    """How long a postponed auto-off waits once drying is over (upstream #3660).

    The drying delay when the plug switches off after drying anyway (which then
    takes over, see ``on_drying_complete``), else the plug's own off delay.
    """
    minutes = plug.off_delay_after_drying_minutes if plug.auto_off_after_drying else plug.off_delay_minutes
    return max(0, int(minutes or 0)) * 60


def is_script_plug(plug) -> bool:
    """A Home Assistant script entity: it can be run, not switched."""
    entity = getattr(plug, "ha_entity_id", None)
    return bool(getattr(plug, "plug_type", None) == "homeassistant" and entity and entity.startswith("script."))


def is_monitor_only(plug) -> bool:
    """An MQTT meter without a configured command topic."""
    return getattr(plug, "plug_type", None) == "mqtt" and not getattr(plug, "mqtt_command_topic", None)


def can_auto_turn_off(plug) -> bool:
    return not is_script_plug(plug) and not is_monitor_only(plug)


def printer_busy(printer_id: int) -> bool:
    """A print is running, or a dispatch holds the printer (stagger wait, upload, preheat) before it starts."""
    from backend.app.services.background_dispatch import background_dispatch  # lazy: heavy module, import order

    return printer_manager.is_print_active(printer_id) or background_dispatch.has_work_for_printer(printer_id)


async def run_linked_scripts(printer_id: int, plug_state: str, db: AsyncSession) -> int:
    """Run the Home Assistant scripts linked to a printer after its plug switched; how many ran.

    ON runs the scripts with ``auto_on``, OFF those with ``auto_off``. ``enabled`` is the script's
    automation switch here exactly as it is at print start (``on_print_start``): a disabled script
    is run by nothing but its own button. Never raises — a script that fails must not undo, or be
    reported as, the switch that triggered it; the outcome is logged by the script's name only.
    """
    from backend.app.models.smart_plug import SmartPlug

    wanted = "auto_on" if plug_state == "ON" else "auto_off"
    ran = 0
    try:
        rows = await db.execute(select(SmartPlug).where(SmartPlug.printer_id == printer_id).order_by(SmartPlug.id))
        scripts = [p for p in rows.scalars().all() if is_script_plug(p) and p.enabled and getattr(p, wanted)]
        for script in scripts:
            name = script.name
            try:
                service = await smart_plug_manager.get_service_for_plug(script, db)
                if await service.turn_on(script):  # a script is run by calling turn_on
                    ran += 1
                    logger.info("Ran script '%s' after printer %s power %s", name, printer_id, plug_state)
                else:
                    logger.warning("Script '%s' did not run after printer %s power %s", name, printer_id, plug_state)
            except Exception as e:
                logger.error("Failed to run script '%s' (%s)", name, type(e).__name__)
    except Exception as e:
        logger.warning("Could not run the scripts linked to printer %s (%s)", printer_id, type(e).__name__)
    return ran


# (printer id, state) -> when its scripts last ran after an AUTOMATIC switch. Two plugs feeding one
# printer both switch off after a print; the printer turned off once. Keyed by the printer, so it is
# listed in ``printer_deletion._ID_KEYED``: the next printer given this id starts without it.
_recent_automatic_script_runs: dict[tuple[int, str], float] = {}
_AUTOMATIC_SCRIPT_RUN_WINDOW_S = 120.0


async def plug_switched(
    plug,
    on: bool,
    *,
    scripts: Literal["automatic", "manual", "none"],
    db: AsyncSession | None = None,
    may_run: Callable[[], bool] | None = None,
) -> None:
    """THE call every place makes after a plug accepted a switch: the relay announce and the linked scripts.

    One seam, so a new switch site cannot announce the switch and forget the scripts — and it must
    say which rule applies (``scripts`` has no default; ``test_mqtt_relay_events.py`` fails a switch
    that does not come through here). ``plug`` needs ``id``, and for scripts ``printer_id``,
    ``plug_type``, ``ha_entity_id`` and ``controls_printer_power`` — a row or a stand-in.

    - ``"manual"`` — the operator's explicit on / off: the scripts of the plug's printer run for any
      plug that is not itself a script, on ``db``.
    - ``"automatic"`` — BamDude switched it (schedule, auto-off, failure detection). Only a plug that
      FEEDS the printer counts (``controls_printer_power`` — the flag that also decides "the printer
      went offline"): an accessory switching is not the printer turning on or off. Once per printer
      and direction within the window, however many plugs feed it. ``may_run`` is the caller's proof
      that its print / printer is still the one it acted for; an automatic ON also stays behind the
      crash-start pause, like the automatic ON of a plug itself.
    - ``"none"`` — the announce alone: print start, whose "on" scripts are linked plugs in its own
      loop; the queue waking a printer, whose print start follows; a toggle.
    """
    await _switched(plug.id, on)
    printer_id = getattr(plug, "printer_id", None)
    if scripts == "none" or not printer_id or is_script_plug(plug):
        return
    state = "ON" if on else "OFF"
    if scripts == "manual":
        await run_linked_scripts(printer_id, state, db)
        return
    if not getattr(plug, "controls_printer_power", True):
        return
    if may_run is not None and not may_run():
        return
    if on and not farm_startup_guard.allowed():
        return
    now = time.monotonic()
    last = _recent_automatic_script_runs.get((printer_id, state))
    if last is not None and now - last < _AUTOMATIC_SCRIPT_RUN_WINDOW_S:
        return
    _recent_automatic_script_runs[(printer_id, state)] = now
    try:
        # Its own short read: the caller's session may hold unflushed switch bookkeeping, and a
        # script's HTTP call must not sit inside that transaction.
        from backend.app.core.database import async_session

        async with async_session() as session:
            await run_linked_scripts(printer_id, state, session)
    except Exception as e:
        logger.warning("Could not run the scripts linked to printer %s (%s)", printer_id, type(e).__name__)


class UnknownPlugTypeError(ValueError):
    """A plug type no driver claims.

    Raised rather than defaulted. A default here is not a fallback, it is a wrong
    answer delivered confidently: the old ``return tasmota_service`` sent an
    HTTP poll to an ``ip_address`` the plug does not have, and fed the result
    into per-print energy.
    """

    def __init__(self, plug_type: str | None):
        super().__init__(f"No smart-plug driver for plug_type {plug_type!r} – add it to get_service_for_plug()")
        self.plug_type = plug_type


class SmartPlugManager:
    """Manages smart plug automation and delayed turn-off."""

    def __init__(self):
        self._pending_off: dict[int, asyncio.Task] = {}  # plug_id -> task
        self._pending_off_printers: dict[int, int] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._scheduler_task: asyncio.Task | None = None
        self._snapshot_task: asyncio.Task | None = None
        self._history_task: asyncio.Task | None = None
        self._last_schedule_check: dict[tuple[int, str], str] = {}  # (plug_id, action) -> local date/minute

    def has_pending_auto_off(self, printer_id: int) -> bool:
        """Read-only: a delayed turn-off scheduled by this printer's completion is still waiting."""
        for plug_id, owner in self._pending_off_printers.items():
            task = self._pending_off.get(plug_id)
            if owner == printer_id and task is not None and not task.done():
                return True
        return False

    def cancel_pending_off_for_printer(self, printer_id: int) -> None:
        """Cancel the delayed turn-offs this printer's last completion scheduled.

        For a queued job that has claimed the printer: preheat, the stagger wait and
        the upload all run before the print starts, so ``on_print_start`` cancels too
        late and the delay could cut power mid-dispatch."""
        for plug_id, owner in list(self._pending_off_printers.items()):
            if owner == printer_id:
                logger.info(
                    "Cancelling pending auto-off for plug %s: a queued job claimed printer %s", plug_id, printer_id
                )
                self._cancel_pending_off(plug_id)

    async def get_service_for_plug(self, plug: "SmartPlug", db: AsyncSession | None = None):
        """The single place a plug type becomes a driver.

        For HA plugs, configures the service with current settings from DB.

        Every type is named explicitly and an unknown one raises. It used to end
        in a bare ``return tasmota_service``, which meant a type this chain had
        not been taught about did not fail — it quietly got Tasmota's answer, an
        HTTP poll against an ``ip_address`` that such a plug does not have. Since
        this feeds per-print energy, that is a WRONG number rather than a missing
        one, and nothing anywhere looks broken.

        It was harmless only by luck: every shipping type happened to be listed.
        The mqtt branch had to be added by m113 for exactly this reason, and the
        zigbee one would have been the next instance. A total mapping means the
        next type added is a loud error at the one site that has to know, instead
        of silent Tasmota everywhere downstream.
        """
        if plug.plug_type == "tasmota":
            return tasmota_service
        if plug.plug_type == "homeassistant":
            # Configure HA service with current settings
            await self._configure_ha_service(db)
            return homeassistant_service
        if plug.plug_type == "rest":
            return rest_smart_plug_service
        if plug.plug_type == "mqtt":
            return mqtt_smart_plug_service
        if plug.plug_type == "zigbee":
            # Imported here rather than at module scope: the zigbee package
            # pulls zigpy in, and this module is imported during startup long
            # before the coordinator exists.
            from backend.app.services.zigbee.driver import zigbee_smart_plug_service

            return zigbee_smart_plug_service
        raise UnknownPlugTypeError(plug.plug_type)

    async def _configure_ha_service(self, db: AsyncSession | None = None):
        """Use the effective HA switch before handing the driver to a caller."""
        from backend.app.api.routes.settings import get_homeassistant_settings

        try:
            if db:
                # Use provided session
                ha_settings = await get_homeassistant_settings(db)
            else:
                # Create new session
                from backend.app.core.database import async_session

                async with async_session() as session:
                    ha_settings = await get_homeassistant_settings(session)

            if ha_settings["ha_enabled"]:
                homeassistant_service.configure(ha_settings["ha_url"], ha_settings["ha_token"])
                return
        except Exception as e:
            logger.warning("Failed to configure HA service: %s", e)
        # Drop credentials from the shared driver even if it was used earlier.
        homeassistant_service.configure("", "")

    def set_event_loop(self, loop: asyncio.AbstractEventLoop):
        """Set the event loop for async operations."""
        self._loop = loop

    def start_scheduler(self):
        """Start the background scheduler for time-based plug control."""
        if self._scheduler_task is None:
            self._scheduler_task = asyncio.create_task(self._schedule_loop())
            logger.info("Smart plug scheduler started")
        if self._snapshot_task is None:
            self._snapshot_task = asyncio.create_task(self._snapshot_loop())
            logger.info("Smart plug energy snapshot loop started")
        if self._history_task is None:
            self._history_task = asyncio.create_task(self._history_loop())
            logger.info("Measurement history loop started")

    async def stop_scheduler(self):
        tasks = [task for task in (self._scheduler_task, self._snapshot_task, self._history_task) if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._scheduler_task = self._snapshot_task = self._history_task = None
        logger.info("Smart plug scheduler and energy readers stopped")

    async def _history_loop(self):
        """Flush what was reported, read what does not report, prune daily.

        One loop for three jobs because they share a schedule — and because
        pruning has nowhere else to live: the reporting paths write from
        callbacks, and a callback cannot hold "once a day".
        """
        from backend.app.core.database import async_session
        from backend.app.services.measurement_history import (
            flush_buffered,
            prune,
            resolve_sample_seconds,
            sample_polled_plugs,
        )
        from backend.app.services.meter_watch import meter_watch
        from backend.app.services.power_alerts import run_power_alerts
        from backend.app.services.sensor_alerts import run_sensor_alerts

        await asyncio.sleep(20)  # let the rest of the application finish booting
        since_prune = 0.0
        while True:
            interval = 60
            try:
                async with async_session() as db:
                    interval = await resolve_sample_seconds(db)
                    await sample_polled_plugs(db)
                    await flush_buffered(db)
                    # Same tick, same session: the alerts read what the flush
                    # just wrote. Wrapped inside run_sensor_alerts — this loop
                    # also prunes, and an exception here would stop that too.
                    await run_sensor_alerts(db)
                    # Power limits of the plugs, on the readings just written --
                    # in the background, not only while a page asks for status.
                    await run_power_alerts(db)
                # The meter watch reads what the flush just wrote, at most every five
                # minutes, each plug in its own short session (spec plug-meter-watchdog
                # W5, W12). Guarded on its own: it must never cost the loop its prune.
                try:
                    await meter_watch.sweep(async_session, interval)
                except Exception as exc:  # noqa: BLE001 — the watch is never the loop's reason to stop
                    logger.warning("Meter watch sweep failed: %s", exc)
                async with async_session() as db:
                    since_prune += interval
                    if since_prune >= 24 * 60 * 60:
                        since_prune = 0.0
                        await prune(db)
            except Exception as exc:  # noqa: BLE001 — the loop must outlive one bad cycle
                logger.error("Measurement history cycle failed: %s", exc)
            await asyncio.sleep(interval)

    async def _schedule_loop(self):
        """Background loop that checks scheduled on/off times every minute."""
        while True:
            try:
                await self._check_schedules()
            except Exception as e:
                logger.error("Error in schedule check: %s", e)

            # Wait until the next minute
            await asyncio.sleep(60)

    async def _snapshot_loop(self):
        """Background loop that captures each plug's lifetime energy counter hourly.

        Powers date-range queries in "total consumption" energy mode (upstream #941).
        Takes a snapshot shortly after startup so the first bucket isn't empty,
        then every hour.
        """
        # Short warm-up delay so other services finish booting; still gives us
        # an initial snapshot well before the first hour mark.
        await asyncio.sleep(30)
        while True:
            # The price first (m245): with a Home Assistant sensor as its source it is read once per
            # tick, BEFORE this tick's snapshots, so the steps that start at them are costed at the
            # price of their hour. Its own transactions, no session open around the network read;
            # a failed read keeps the last price and never costs the tick its snapshots.
            try:
                from backend.app.services import energy_price

                await energy_price.refresh_from_homeassistant()
            except Exception as e:
                logger.warning("Electricity price refresh failed: %s", type(e).__name__)
            try:
                await self._capture_energy_snapshots()
            except Exception as e:
                logger.error("Error in energy snapshot capture: %s", e)
            await asyncio.sleep(3600)  # 1 hour

    async def _capture_energy_snapshots(self):
        """Capture one energy snapshot row per plug with a usable lifetime counter."""
        from backend.app.core.database import async_session
        from backend.app.models.smart_plug import SmartPlug
        from backend.app.models.smart_plug_energy_snapshot import SmartPlugEnergySnapshot

        async with async_session() as db:
            plugs_result = await db.execute(select(SmartPlug).where(SmartPlug.enabled.is_(True)))
            plugs = list(plugs_result.scalars().all())
            if not plugs:
                return

            readings: list[tuple[int, str | None, datetime, float]] = []
            for plug in plugs:
                # Captured before the read (spec plug-meter-watchdog W2): a counter that answers after
                # the plug was reconfigured is the old source's and is not stored as the new one's.
                token = plug.measurement_source_id
                try:
                    service = await self.get_service_for_plug(plug, db)
                    energy = await service.get_energy(plug)
                except Exception as e:
                    logger.debug("Snapshot: failed to read energy from plug %s: %s", plug.id, e)
                    continue
                if not energy:
                    continue
                read_at = datetime.now(timezone.utc)

                # Relay the reading before the lifetime-counter gate below: a
                # plug that reports watts but keeps no cumulative counter is
                # skipped for snapshots and still worth publishing. Hourly, so
                # this is a heartbeat rather than a firehose — the report-driven
                # history writer is where per-report data lives.
                try:
                    from backend.app.services.mqtt_relay import mqtt_relay

                    await mqtt_relay.on_smart_plug_energy(
                        plug_id=plug.id,
                        plug_name=plug.name,
                        power=_reading(energy, "power"),
                        energy_today=_reading(energy, "today"),
                        energy_total=_reading(energy, "total"),
                    )
                except Exception:
                    pass  # A relay failure must not cost us the snapshot.

                lifetime = energy.get("total")
                if lifetime is None:
                    # No lifetime counter configured for this plug — a figure
                    # that resets cannot feed cumulative snapshots.
                    continue
                readings.append((plug.id, token, read_at, float(lifetime)))

            if not readings:
                return
            from backend.app.services.meter_source import admits, naive_utc, source_guard

            captured = 0
            async with source_guard():
                current = {
                    plug_id: (token, since)
                    for plug_id, token, since in await db.execute(
                        select(SmartPlug.id, SmartPlug.measurement_source_id, SmartPlug.measurement_source_since).where(
                            SmartPlug.id.in_({r[0] for r in readings})
                        )
                    )
                }
                for plug_id, token, read_at, lifetime in readings:
                    if not admits(current.get(plug_id), token, read_at):
                        continue
                    moment = naive_utc(read_at)
                    db.add(SmartPlugEnergySnapshot(plug_id=plug_id, recorded_at=moment, lifetime_kwh=lifetime))
                    captured += 1
                if captured:
                    await db.commit()
            if captured:
                logger.info("Captured %d energy snapshot(s)", captured)

    @staticmethod
    async def record_energy_snapshot(db, plug_id: int, lifetime_kwh: float | None, at: datetime | None = None) -> bool:
        """Store one lifetime-counter reading, outside the hourly loop.

        Called at print start and print end, where the counter has just been
        read anyway to compute per-print energy. Free to record, and it makes
        the range report land on real boundaries instead of on whichever hour
        the loop last happened to fire: a "today" total asked for right after a
        print finished used to answer with a counter up to an hour stale.

        Safe to add rows at any density. ``_sum_snapshot_deltas`` takes
        ``endpoint - baseline`` per plug — the last snapshot at or before each
        end of the range — rather than summing consecutive pairs, so extra
        points can only move those two nearer the range edges. Nothing
        double-counts.

        Does not commit: the callers are already inside a transaction that owns
        the archive row this reading belongs to, and a snapshot that survived
        while the energy figure beside it rolled back would be worse than none.
        """
        from backend.app.models.smart_plug_energy_snapshot import SmartPlugEnergySnapshot

        if lifetime_kwh is None:
            return False
        from backend.app.services.meter_source import naive_utc

        db.add(
            SmartPlugEnergySnapshot(
                plug_id=plug_id,
                recorded_at=naive_utc(at),
                lifetime_kwh=float(lifetime_kwh),
            )
        )
        return True

    async def _check_schedules(self):
        """Check all plugs for scheduled on/off times."""
        from backend.app.core.database import async_session
        from backend.app.models.smart_plug import SmartPlug

        now = datetime.now()
        current_time = now.strftime("%H:%M")
        # A successful minute belongs to one calendar day. Manual control must
        # neither consume tomorrow's schedule nor re-arm this minute's action.
        scheduled_minute = now.strftime("%Y-%m-%d %H:%M")

        async with async_session() as db:
            result = await db.execute(
                select(SmartPlug).where(
                    SmartPlug.enabled.is_(True),
                    SmartPlug.schedule_enabled.is_(True),
                )
            )
            plugs = result.scalars().all()

            for plug in plugs:
                if is_monitor_only(plug):
                    continue
                # Per-plug, deliberately: this loop drives scheduled power for
                # the whole farm, and it had no guard at all. One plug that
                # cannot be resolved or reached would abort the pass, so every
                # plug after it silently missed its schedule — a printer left on
                # overnight because an unrelated plug was misconfigured. The
                # monitor loop above already isolates per plug; this one now
                # does too.
                try:
                    service = await self.get_service_for_plug(plug, db)
                except Exception:
                    logger.exception("Schedule: no driver for plug '%s', skipping it this pass", plug.name)
                    continue

                # Check if we should turn on
                if plug.schedule_on_time == current_time and farm_startup_guard.allowed():
                    last_check = self._last_schedule_check.get((plug.id, "on"))
                    if last_check != scheduled_minute:
                        logger.info("Schedule: Turning on plug '%s' at %s", plug.name, current_time)
                        success = await service.turn_on(plug) if farm_startup_guard.allowed() else False
                        if success:
                            plug.last_state = "ON"
                            plug.last_checked = datetime.now(timezone.utc)
                            self._last_schedule_check[(plug.id, "on")] = scheduled_minute
                            await plug_switched(plug, True, scripts="automatic")

                # Check if we should turn off
                if plug.schedule_off_time == current_time:
                    last_check = self._last_schedule_check.get((plug.id, "off"))
                    if last_check != scheduled_minute:
                        logger.info("Schedule: Turning off plug '%s' at %s", plug.name, current_time)
                        success = await service.turn_off(plug)
                        if success:
                            plug.last_state = "OFF"
                            plug.last_checked = datetime.now(timezone.utc)
                            self._last_schedule_check[(plug.id, "off")] = scheduled_minute
                            # Mark printer offline if linked — but only for the plug
                            # that feeds its mains, not an accessory (#2629).
                            if plug.printer_id and plug.controls_printer_power:
                                printer_manager.mark_printer_offline(plug.printer_id)
                            await plug_switched(plug, False, scripts="automatic")

            await db.commit()

    async def _get_plugs_for_printer(self, printer_id: int, db: AsyncSession) -> "list[SmartPlug]":
        """Get all smart plugs linked to a printer (#903).

        Returns all plugs so that on_print_start/on_print_complete can iterate
        over them (e.g., a power plug + an air filter switch).
        """
        from backend.app.models.smart_plug import SmartPlug

        result = await db.execute(select(SmartPlug).where(SmartPlug.printer_id == printer_id))
        return list(result.scalars().all())

    async def on_print_start(self, printer_id: int, db: AsyncSession, *, may_run=None):
        """Called when a print starts - turn on plug if configured."""
        plugs = await self._get_plugs_for_printer(printer_id, db)

        if may_run is not None and not may_run():
            return
        needs_refresh = False
        for plug in plugs:
            if needs_refresh:
                # Rollback expires instances already loaded in this session.
                await db.refresh(plug)
                needs_refresh = False
            if may_run is not None and not may_run():
                return
            if not plug.enabled:
                logger.debug("Smart plug '%s' is disabled, skipping auto-on", plug.name)
                continue

            # Cancel any pending off task FIRST — a re-print must abort a
            # scheduled auto-off regardless of the plug's auto_on setting
            # (#1890). Previously this lived behind the auto_on gate, so a plug
            # with auto_on disabled kept its pending off and cut power mid-print.
            self._cancel_pending_off(plug.id)

            if not plug.auto_on or is_monitor_only(plug):
                continue

            # Turn on the plug
            plug_name = plug.name
            logger.info("Print started on printer %s, turning on plug '%s'", printer_id, plug_name)
            try:
                service = await self.get_service_for_plug(plug, db)
                if may_run is not None and not may_run():
                    return
                success = await service.turn_on(plug)
                if success:
                    plug.last_state = "ON"
                    plug.last_checked = datetime.now(timezone.utc)
                    plug.auto_off_executed = False
                    await db.commit()
                    # No linked scripts from here: the "on" scripts are linked plugs with
                    # auto_on, run by this very loop.
                    await plug_switched(plug, True, scripts="none")
            except Exception:
                # A failed service or DB transaction must not suppress the
                # other plugs linked to this printer. Rollback clears a failed
                # session before the next device is resolved.
                await db.rollback()
                needs_refresh = True
                logger.exception("Failed to turn on plug '%s' for printer %s", plug_name, printer_id)

    async def on_print_complete(
        self, printer_id: int, status: str, db: AsyncSession, *, may_run: Callable[[], bool] | None = None
    ):
        """Called when a print completes - schedule turn off if configured.

        Only triggers auto-off on successful completion (status='completed').
        Failed prints keep the printer powered on for user investigation.
        """
        plugs = await self._get_plugs_for_printer(printer_id, db)

        if may_run is not None and not may_run():
            logger.info("Skipping stale print auto-off after plug lookup for printer %s", printer_id)
            return

        for plug in plugs:
            if not plug.enabled:
                logger.debug("Smart plug '%s' is disabled, skipping auto-off", plug.name)
                continue

            if not plug.auto_off:
                logger.debug("Smart plug '%s' auto_off is disabled", plug.name)
                continue

            if not can_auto_turn_off(plug):
                continue

            # Only auto-off on successful completion, not on failures
            # This allows the user to investigate errors before power-off
            if status != "completed":
                logger.info(
                    f"Print on printer {printer_id} ended with status '{status}', "
                    f"skipping auto-off for plug '{plug.name}' to allow investigation"
                )
                continue

            logger.info(
                "Print completed successfully on printer %s, scheduling turn-off for plug '%s'",
                printer_id,
                plug.name,
            )

            if may_run is not None:
                self._schedule_off_per_mode(plug, printer_id, may_run=may_run)
            else:
                self._schedule_off_per_mode(plug, printer_id)

    def _schedule_off_per_mode(self, plug: "SmartPlug", printer_id: int, *, may_run=None):
        """Schedule an auto-off using the plug's configured off strategy.

        Honours the per-plug ``off_delay_mode`` — ``time`` waits
        ``off_delay_minutes``; ``temperature`` waits until the nozzle drops
        below ``off_temp_threshold``, or the bed below ``off_bed_temp_threshold``
        (``off_temp_source``, upstream #3464) (#1890 — the queue/scheduler auto-off
        paths used to hardcode 50°C / 600s and ignore these settings). Both
        branches register a cancellable task in ``_pending_off``, so a re-print
        cancels the pending off via :meth:`on_print_start`.
        """
        if plug.off_delay_mode == "temperature":
            self._schedule_temp_based_off(
                plug, printer_id, plug.off_temp_threshold, **({"may_run": may_run} if may_run else {})
            )
        else:
            # Default / "time": also the safe fallback for any unexpected value.
            self._schedule_delayed_off(
                plug, printer_id, plug.off_delay_minutes * 60, **({"may_run": may_run} if may_run else {})
            )

    async def schedule_off_after_queue_job(
        self, printer_id: int, db: AsyncSession, *, may_run: Callable[[], bool] | None = None
    ):
        """Schedule auto-off for a printer after a queue job that opted in.

        The print-queue "auto off after this job" toggle (``auto_off_after``) is
        a per-job override, independent of the plug's global ``auto_off`` flag —
        so unlike :meth:`on_print_complete` this does NOT gate on ``plug.auto_off``.
        It honours ``enabled`` and the plug's ability to switch off, and uses each plug's configured off
        strategy via :meth:`_schedule_off_per_mode`. Replaces the three inline
        ``wait_for_cooldown(50°C, 600s)`` blocks that ignored plug settings,
        fired on the cooldown *timeout* regardless of print state, and could not
        be cancelled by a re-print (#1890).
        """
        plugs = await self._get_plugs_for_printer(printer_id, db)
        if may_run is not None and not may_run():
            return
        for plug in plugs:
            if not plug.enabled:
                logger.debug("Smart plug '%s' is disabled, skipping queue auto-off", plug.name)
                continue
            if not can_auto_turn_off(plug):
                continue
            logger.info(
                "Queue job finished on printer %s, scheduling turn-off for plug '%s'",
                printer_id,
                plug.name,
            )
            self._schedule_off_per_mode(plug, printer_id, **({"may_run": may_run} if may_run else {}))

    async def on_drying_complete(self, printer_id: int, db: AsyncSession):
        """Schedule turn-off for plugs flagged ``auto_off_after_drying`` when
        an AMS drying cycle finishes on this printer (upstream Bambuddy
        #1349).

        Mirrors :meth:`on_print_complete` but uses the drying-specific
        toggle and delay. Iterates every plug linked to the printer and
        fires only on the ones the user has opted-in via the per-plug
        toggle. Always uses the time-delay branch — temperature-based
        cooldown is about the printer's hotend, which isn't meaningful
        after a drying cycle (the AMS chamber is the thing that's hot,
        and BamDude doesn't track its temperature).
        """
        plugs = await self._get_plugs_for_printer(printer_id, db)
        if not plugs:
            return

        for plug in plugs:
            if not plug.enabled:
                logger.debug("Smart plug '%s' is disabled, skipping drying auto-off", plug.name)
                continue

            if not plug.auto_off_after_drying:
                logger.debug("Smart plug '%s' auto_off_after_drying is disabled, skipping", plug.name)
                continue

            if not can_auto_turn_off(plug):
                continue

            logger.info(
                "Drying completed on printer %s, scheduling turn-off for plug '%s' in %d min",
                printer_id,
                plug.name,
                plug.off_delay_after_drying_minutes,
            )
            self._schedule_delayed_off(plug, printer_id, plug.off_delay_after_drying_minutes * 60)

    def _schedule_delayed_off(self, plug: "SmartPlug", printer_id: int, delay_seconds: int, *, may_run=None):
        """Schedule turn-off after delay."""
        # Cancel any existing task for this plug
        self._cancel_pending_off(plug.id)

        logger.info("Scheduling turn-off for plug '%s' in %s seconds", plug.name, delay_seconds)

        # Mark as pending in database (survives restarts)
        task = asyncio.create_task(
            self._delayed_off(
                plug.id,
                plug.plug_type,
                printer_id,
                delay_seconds,
                after_drying_seconds=_after_drying_seconds(plug),
                may_run=may_run,
            )
        )
        self._pending_off[plug.id] = task
        self._pending_off_printers[plug.id] = printer_id
        spawn_background_task(
            self._mark_auto_off_pending(
                plug.id,
                True,
                may_run=lambda: self._pending_off.get(plug.id) is task,
                target=(plug.plug_type, printer_id),
            ),
            name=f"mark-auto-off-pending-{plug.id}",
        )

    @staticmethod
    async def _off_target(plug_id: int, plug_type: str, printer_id: int) -> "SmartPlug | None":
        """Check the scheduled binding before reading the current control configuration.

        None too while a queued job holds the printer: it is preparing to print – preheat, the stagger wait, the
        upload – and the power stays on. The claim cancels the pending offs it finds
        (``cancel_pending_off_for_printer``), but a completion's off is planned in a background task after its
        queue row has closed, so a claim can land before that off exists; every off asks here before it switches.
        """
        from backend.app.core.database import async_session
        from backend.app.models.smart_plug import SmartPlug
        from backend.app.services.printer_occupancy import active_claim_printer_ids

        async with async_session() as db:
            current = await db.get(SmartPlug, plug_id)
            if (
                current
                and current.enabled
                and current.printer_id == printer_id
                and current.plug_type == plug_type
                and can_auto_turn_off(current)
            ):
                if printer_id in await active_claim_printer_ids(db):
                    logger.info(
                        "Skipping auto-off for plug %s: a queued job has claimed printer %s", plug_id, printer_id
                    )
                    return None
                return current
        return None

    async def _delayed_off(
        self,
        plug_id: int,
        plug_type: str,
        printer_id: int,
        delay_seconds: int,
        *,
        after_drying_seconds: int = 0,
        may_run: Callable[[], bool] | None = None,
    ):
        """Wait and turn off."""
        try:
            await asyncio.sleep(delay_seconds)
            if may_run is not None and not may_run():
                return

            # #1890: never cut power while a print is loaded / running. The
            # delay fires unconditionally after N minutes, so if the user
            # re-started (or reprinted) in the meantime, the printer is active
            # again — skip the off and clear the pending flag rather than
            # killing the print mid-way.
            if printer_busy(printer_id):
                logger.info(
                    "Skipping auto-off for plug %s: printer %s is printing or a job is dispatching to it (state=%s)",
                    plug_id,
                    printer_id,
                    getattr(printer_manager.get_status(printer_id), "state", "unknown"),
                )
                await self._mark_auto_off_pending(plug_id, False)
                return

            # Never cut power under a drying cycle either (upstream #3660).
            await self._wait_out_drying(plug_id, printer_id, after_drying_seconds)
            if may_run is not None and not may_run():
                return

            plug_info = await self._off_target(plug_id, plug_type, printer_id)
            if plug_info is None:
                await self._mark_auto_off_pending(plug_id, False, may_run=may_run)
                return
            service = await self.get_service_for_plug(plug_info)
            if (may_run is not None and not may_run()) or printer_busy(printer_id):
                return
            success = await service.turn_off(plug_info)

            # Mark auto_off_executed in database and update printer status
            if success:
                logger.info("Turned off plug %s after time delay", plug_id)
                if may_run is None:
                    await self._mark_auto_off_executed(plug_id)
                else:
                    await self._mark_auto_off_executed(plug_id, may_run=may_run)
                # Mark the printer as offline immediately — mains plug only (#2629)
                if plug_info.controls_printer_power and (may_run is None or may_run()):
                    printer_manager.mark_printer_offline(printer_id)
                await plug_switched(plug_info, False, scripts="automatic", may_run=may_run)

        except asyncio.CancelledError:
            logger.debug("Delayed turn-off cancelled for plug %s", plug_id)
        finally:
            if self._pending_off.get(plug_id) is asyncio.current_task():
                self._pending_off.pop(plug_id, None)
                self._pending_off_printers.pop(plug_id, None)

    async def _wait_out_drying(self, plug_id: int, printer_id: int, after_drying_seconds: int) -> None:
        """Hold a pending auto-off while an AMS on the printer dries (upstream #3660).

        Switching the printer off stops the cycle. A print that finished
        during drying, a queue job's auto-off, or one unit's drying finishing
        while another still dries: all wait here, then the off runs
        ``after_drying_seconds`` after the last cycle ended. The task stays
        pending meanwhile, so a print start still cancels it, and so does
        ``on_drying_complete`` when it schedules the drying auto-off.

        A printer that has not reported yet (just after a restart) is given
        ``_DRYING_UNKNOWN_WAIT_SECONDS``; one still silent then is switched
        off as before. One that goes out of sight under a cycle this wait saw
        (a Wi-Fi drop, a broker restart) is waited for while that cycle could
        still run by the countdown it last showed, plus
        ``_DRYING_UNSEEN_SLACK_SECONDS``: a drop never spends the allowance of
        a printer that has not reported, and only after that time does it count.
        A printer already out of sight at the wait's first look is given the
        same by the last report its client holds, counted from its arrival
        (``_unseen_drying_seconds``). A printer BamDude itself switched off
        while it was in sight (its mains plug: a person, the schedule, another
        auto-off; ``printer_manager.power_cut_by_bamdude``) is given neither:
        the cycle went with the power, and it is treated as upstream treats
        every silent printer – the not-reported allowance, then the drying
        delay when the wait had seen a cycle.
        """
        waited_unknown = 0
        # Seconds the cycle last seen may still run while the printer is out of sight.
        unseen_left = 0
        first_look = True
        while True:
            postponed = False
            while True:
                drying = _printer_drying(printer_id)
                if drying is None and printer_manager.power_cut_by_bamdude(printer_id):
                    # BamDude switched the printer off: the cycle it showed went with the power.
                    unseen_left = 0
                elif drying is None and first_look:
                    unseen_left = _unseen_drying_seconds(printer_id)
                first_look = False
                if drying is None and unseen_left > 0:
                    if not postponed:
                        logger.info(
                            "Postponing auto-off for plug %s: printer %s is out of sight under an AMS drying cycle",
                            plug_id,
                            printer_id,
                        )
                        postponed = True
                    await asyncio.sleep(_DRYING_POLL_SECONDS)
                    unseen_left -= _DRYING_POLL_SECONDS
                    continue
                if drying is None and waited_unknown < _DRYING_UNKNOWN_WAIT_SECONDS:
                    await asyncio.sleep(_DRYING_POLL_SECONDS)
                    waited_unknown += _DRYING_POLL_SECONDS
                    continue
                if not drying:
                    unseen_left = 0
                    break
                unseen_left = drying * 60 + _DRYING_UNSEEN_SLACK_SECONDS
                if not postponed:
                    logger.info(
                        "Postponing auto-off for plug %s: an AMS on printer %s is drying",
                        plug_id,
                        printer_id,
                    )
                    postponed = True
                await asyncio.sleep(_DRYING_POLL_SECONDS)
            if not postponed or after_drying_seconds <= 0:
                return
            logger.info(
                "Drying on printer %s is over, turning off plug %s in %s seconds",
                printer_id,
                plug_id,
                after_drying_seconds,
            )
            await asyncio.sleep(after_drying_seconds)
            # Look once more: a cycle started meanwhile is waited out the same way.

    def _schedule_temp_based_off(self, plug: "SmartPlug", printer_id: int, temp_threshold: int, *, may_run=None):
        """Monitor temperature and turn off when below threshold."""
        # Cancel any existing task for this plug
        self._cancel_pending_off(plug.id)

        logger.info(
            "Scheduling temperature-based turn-off for plug '%s' (waits for: %s, nozzle threshold: %s°C, "
            "bed threshold: %s°C)",
            plug.name,
            plug.off_temp_source,
            temp_threshold,
            plug.off_bed_temp_threshold,
        )

        # Mark as pending in database (survives restarts)
        task = asyncio.create_task(
            self._temp_based_off(
                plug.id,
                plug.plug_type,
                printer_id,
                temp_threshold,
                temp_source=plug.off_temp_source,
                bed_temp_threshold=plug.off_bed_temp_threshold,
                after_drying_seconds=_after_drying_seconds(plug),
                may_run=may_run,
            )
        )
        self._pending_off[plug.id] = task
        self._pending_off_printers[plug.id] = printer_id
        spawn_background_task(
            self._mark_auto_off_pending(
                plug.id,
                True,
                may_run=lambda: self._pending_off.get(plug.id) is task,
                target=(plug.plug_type, printer_id),
            ),
            name=f"mark-auto-off-pending-{plug.id}",
        )

    async def _temp_based_off(
        self,
        plug_id: int,
        plug_type: str,
        printer_id: int,
        temp_threshold: int,
        *,
        temp_source: str = "nozzle",
        bed_temp_threshold: int = 35,
        after_drying_seconds: int = 0,
        may_run: Callable[[], bool] | None = None,
    ):
        """Poll temperature until below threshold, then turn off.

        ``temp_source`` is what has to cool (upstream #3464): the nozzle (both
        nozzles on dual-extruder H2 printers) below ``temp_threshold``, or the
        bed below ``bed_temp_threshold``.
        """
        try:
            check_interval = 10  # seconds
            max_wait = 3600  # 1 hour max
            elapsed = 0

            while elapsed < max_wait:
                if may_run is not None and not may_run():
                    return
                status = printer_manager.get_status(printer_id)

                if status:
                    cooled, reading = _cooled_down(
                        status.temperatures or {}, temp_source, temp_threshold, bed_temp_threshold
                    )
                    logger.info("Temp check plug %s: %s", plug_id, reading)

                    if cooled:
                        # #1890: the nozzle can dip below the threshold between
                        # a finished print and a fresh one starting (e.g. a
                        # touchscreen reprint during the PREPARE/heating phase).
                        # Guard the turn-off so we never cut power on a loaded
                        # print; keep polling until it's genuinely idle again.
                        if printer_busy(printer_id):
                            logger.info(
                                "Deferring temp-based auto-off for plug %s: printer %s is printing or a job is dispatching to it (state=%s)",
                                plug_id,
                                printer_id,
                                getattr(printer_manager.get_status(printer_id), "state", "unknown"),
                            )
                            await asyncio.sleep(check_interval)
                            elapsed += check_interval
                            continue

                        # Never cut power under a drying cycle either (upstream #3660).
                        await self._wait_out_drying(plug_id, printer_id, after_drying_seconds)
                        if may_run is not None and not may_run():
                            return

                        plug_info = await self._off_target(plug_id, plug_type, printer_id)
                        if plug_info is None:
                            await self._mark_auto_off_pending(plug_id, False, may_run=may_run)
                            return
                        service = await self.get_service_for_plug(plug_info)
                        if (may_run is not None and not may_run()) or printer_busy(printer_id):
                            return
                        success = await service.turn_off(plug_info)

                        # Mark auto_off_executed in database and update printer status
                        if success:
                            logger.info("Turned off plug %s after cooling down: %s", plug_id, reading)
                            if may_run is None:
                                await self._mark_auto_off_executed(plug_id)
                            else:
                                await self._mark_auto_off_executed(plug_id, may_run=may_run)
                            # Mark the printer as offline immediately — mains plug only (#2629)
                            if plug_info.controls_printer_power and (may_run is None or may_run()):
                                printer_manager.mark_printer_offline(printer_id)
                            await plug_switched(plug_info, False, scripts="automatic", may_run=may_run)

                        break

                await asyncio.sleep(check_interval)
                elapsed += check_interval

            if elapsed >= max_wait:
                logger.warning("Temperature-based turn-off timed out for plug %s after %ss", plug_id, max_wait)

        except asyncio.CancelledError:
            logger.debug("Temperature-based turn-off cancelled for plug %s", plug_id)
        finally:
            if self._pending_off.get(plug_id) is asyncio.current_task():
                self._pending_off.pop(plug_id, None)
                self._pending_off_printers.pop(plug_id, None)

    async def _mark_auto_off_pending(
        self, plug_id: int, pending: bool, *, may_run=None, target: tuple[str, int] | None = None
    ):
        """Mark a plug as having a pending auto-off (survives restarts)."""
        try:
            from backend.app.core.credential_config import lock_credential_config
            from backend.app.core.database import async_session
            from backend.app.models.smart_plug import SmartPlug

            async with async_session() as db:
                if target is not None:
                    await lock_credential_config(db)
                result = await db.execute(select(SmartPlug).where(SmartPlug.id == plug_id))
                plug = result.scalar_one_or_none()
                if plug is None or (may_run is not None and not may_run()):
                    return
                if target is not None and (
                    (plug.plug_type, plug.printer_id) != target or not plug.enabled or not can_auto_turn_off(plug)
                ):
                    return
                plug.auto_off_pending = pending
                plug.auto_off_pending_since = datetime.now(timezone.utc) if pending else None
                await db.commit()
                logger.debug("Marked plug %s auto_off_pending=%s", plug_id, pending)
        except Exception as e:
            logger.warning("Failed to update plug %s pending state: %s", plug_id, e)

    async def _mark_auto_off_executed(self, plug_id: int, *, may_run=None):
        """Disable auto-off after it was executed (one-shot behavior unless persistent)."""
        try:
            from backend.app.core.database import async_session
            from backend.app.models.smart_plug import SmartPlug

            async with async_session() as db:
                result = await db.execute(select(SmartPlug).where(SmartPlug.id == plug_id))
                plug = result.scalar_one_or_none()
                if plug and (may_run is None or may_run()):
                    if not plug.auto_off_persistent:
                        plug.auto_off = False  # Disable auto-off (one-shot behavior)
                    plug.auto_off_executed = False  # Reset the flag
                    plug.auto_off_pending = False  # Clear pending state
                    plug.auto_off_pending_since = None
                    plug.last_state = "OFF"
                    plug.last_checked = datetime.now(timezone.utc)
                    await db.commit()
                    if plug.auto_off_persistent:
                        logger.info("Auto-off executed for plug %s (persistent, stays enabled)", plug_id)
                    else:
                        logger.info("Auto-off executed and disabled for plug %s", plug_id)
        except Exception as e:
            logger.warning("Failed to update plug %s after auto-off: %s", plug_id, e)

    def _cancel_pending_off(self, plug_id: int, *, clear_persisted: bool = True):
        """Cancel any pending off task for this plug."""
        if plug_id in self._pending_off:
            logger.debug("Cancelling pending turn-off for plug %s", plug_id)
            self._pending_off[plug_id].cancel()
            del self._pending_off[plug_id]
            self._pending_off_printers.pop(plug_id, None)
            # Clear pending state in database
            if clear_persisted:
                spawn_background_task(
                    self._mark_auto_off_pending(plug_id, False, may_run=lambda: plug_id not in self._pending_off),
                    name=f"mark-auto-off-pending-{plug_id}",
                )

    def pending_off_retirement(self, plug_id: int) -> Callable[[], None]:
        """Capture the task a configuration edit will retire when it commits."""
        task = self._pending_off.get(plug_id)

        def retire() -> None:
            if task is not None and self._pending_off.get(plug_id) is task:
                self._cancel_pending_off(plug_id, clear_persisted=False)

        return retire

    async def stop_auto_off_tasks(self, printer_id: int | None = None):
        tasks = {
            task
            for plug_id, task in self._pending_off.items()
            if printer_id is None or self._pending_off_printers.get(plug_id) == printer_id
        }
        for task in tasks:
            task.cancel()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()

    def cancel_all_pending(self):
        """Cancel all pending turn-off tasks."""
        for plug_id in list(self._pending_off.keys()):
            self._cancel_pending_off(plug_id)

    async def resume_pending_auto_offs(self):
        """Resume any pending auto-offs that were interrupted by a restart.

        Called on startup to check for plugs that had auto-off pending but
        never completed (e.g., due to service restart).
        """
        try:
            from backend.app.core.database import async_session
            from backend.app.models.smart_plug import SmartPlug

            async with async_session() as db:
                # Find all plugs with pending auto-off
                result = await db.execute(
                    select(SmartPlug).where(
                        SmartPlug.auto_off_pending.is_(True),
                        SmartPlug.printer_id.isnot(None),
                    )
                )
                pending_plugs = result.scalars().all()

                for plug in pending_plugs:
                    if not plug.enabled or not can_auto_turn_off(plug):
                        plug.auto_off_pending = False
                        plug.auto_off_pending_since = None
                        await db.commit()
                        continue

                    # Check how long it's been pending (timeout after 2 hours)
                    if plug.auto_off_pending_since:
                        pending_since = plug.auto_off_pending_since
                        if pending_since.tzinfo is None:
                            pending_since = pending_since.replace(tzinfo=timezone.utc)
                        elapsed = (datetime.now(timezone.utc) - pending_since).total_seconds()
                        if elapsed > 7200:  # 2 hours
                            logger.warning(
                                f"Auto-off for plug '{plug.name}' was pending for {elapsed / 60:.0f} minutes, "
                                f"clearing stale pending state"
                            )
                            plug.auto_off_pending = False
                            plug.auto_off_pending_since = None
                            await db.commit()
                            continue

                    logger.info("Resuming pending auto-off for plug '%s' (printer %s)", plug.name, plug.printer_id)

                    # #1890: never resume a power-off onto a live print. If the
                    # printer started a new print during the downtime, the stale
                    # pending off must be dropped, not executed — same guard the
                    # live off-executors use.
                    if printer_busy(plug.printer_id):
                        logger.info(
                            "Not resuming auto-off for plug '%s': printer %s is printing (state=%s); clearing pending",
                            plug.name,
                            plug.printer_id,
                            getattr(printer_manager.get_status(plug.printer_id), "state", "unknown"),
                        )
                        plug.auto_off_pending = False
                        plug.auto_off_pending_since = None
                        await db.commit()
                        continue

                    # Resume the appropriate off mode
                    if plug.off_delay_mode == "temperature":
                        self._schedule_temp_based_off(plug, plug.printer_id, plug.off_temp_threshold)
                    else:
                        # The delay already passed, so the off runs now, through
                        # the same path as a live one: it waits for the printer's
                        # first report and for a drying cycle to end (upstream #3660).
                        logger.info("Time-based auto-off was pending, turning off plug '%s' now", plug.name)
                        self._schedule_delayed_off(plug, plug.printer_id, 0)

                if pending_plugs:
                    logger.info("Resumed %s pending auto-off(s)", len(pending_plugs))

        except Exception as e:
            logger.warning("Failed to resume pending auto-offs: %s", e)


# Global singleton
smart_plug_manager = SmartPlugManager()
