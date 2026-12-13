"""Rebuild MQTT sessions that stopped reconnecting on their own (upstream #2732).

A printer lost its session to a keep-alive timeout at 02:19 and did not come
back until 11:24 — **nine hours offline with the web UI open the whole time**.

``BambuMQTTClient.check_staleness()`` was never going to catch it. Its first line
is ``if self.state.connected and self.is_stale()``, so it only handles the
half-broken session that is *still connected but has gone quiet*. That client had
``connected=False`` from 02:19 onward, so every call returned immediately and
paho's own retry was the only thing left watching. When that stopped making
progress, nothing noticed.

Ours has the same first line, and — unlike upstream — ``check_staleness`` is not
even on a timer here: it is called from ``PrinterManager.get_status()``, i.e.
reactively, when something asks. So a printer nobody is looking at has nothing
watching it at all.

**Four conditions, and the port probe is what makes this safe to run.** A rebuild
happens only when the client is disconnected, has had a message or a recorded
connect attempt, is silent past the grace period, **and its MQTT port still answers**. Without
that last one a farm powered down overnight would churn clients and spam the log
every minute for every machine; with it, a switched-off printer is simply left to
paho, which is the right owner for that case — said once per outage at INFO, so a
printer the sweep passes over is visible in the log (upstream #3946).

⚠️ **Except when paho has stopped.** Its network thread is what retries; once it has
ended nothing ever reconnects the client, so a client without one is rebuilt even
while its port is silent — the new client keeps retrying and connects when the printer
comes back (upstream #3946). And only the sweep's own cancel ends the loop: a stray
``CancelledError`` from something awaited inside a sweep used to end it for good.

The grace period sits well past both the 60 s staleness timeout and the 30 s
maximum reconnect backoff, so a session recovering on its own is never
interrupted.

The rebuild itself needs no new machinery: ``PrinterManager.connect_printer``
already tears down the old client and constructs a fresh one, so paho's QoS-1
queue goes with it and a ``project_file`` left unacked on the dead session cannot
replay into the new one (the #1136 failure mode). Print-lifecycle flags are
carried across explicitly by ``carry_print_lifecycle_from``, so a print that
finished during the dead window is still recognised.
"""

from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import select

from backend.app.core.database import async_session
from backend.app.models.printer import Printer
from backend.app.services.printer_diagnostic import PORT_MQTT, check_port
from backend.app.services.printer_manager import printer_manager

logger = logging.getLogger(__name__)

#: How often the sweep runs.
SWEEP_INTERVAL_SECONDS = 60.0

#: How long a disconnected client must have been silent before we rebuild it.
#: Past the 60 s staleness timeout and the 30 s max reconnect backoff, so a
#: session that is recovering by itself is never cut short.
SILENCE_GRACE_SECONDS = 300.0

#: Minimum gap between two rebuilds of the same printer. A printer whose session
#: dies immediately must not be rebuilt every sweep.
REBUILD_COOLDOWN_SECONDS = 600.0

_last_rebuild: dict[int, float] = {}
#: Printers already reported, in the current outage, as left to paho because their MQTT port is
#: not answering — said once per outage, not every sweep (upstream #3946).
_port_closed_noted: set[int] = set()
_task: asyncio.Task | None = None


def _silence_seconds(client) -> float | None:
    """Age of the last message, or of a never-message client's connect attempt.

    A high-FD paho wake-up socketpair is not replaced by paho reconnects. Such
    a client never reports anything and still needs an owner-controlled rebuild.
    None means neither timestamp is known; a zero attempt timestamp is valid.
    """
    last = getattr(client, "_last_message_time", 0) or 0
    if not last:
        last = getattr(client, "_connect_started_at", None)
        if last is None:
            return None
    return time.time() - last


async def should_rebuild(printer: Printer, client, *, now: float | None = None) -> bool:
    """True when this printer's session is dead and worth rebuilding.

    Separated from the sweep so the decision can be tested without a loop, a
    database or a socket.
    """
    if client is None or client.state.connected:
        return False

    silence = _silence_seconds(client)
    if silence is None or silence < SILENCE_GRACE_SECONDS:
        return False

    now = time.time() if now is None else now
    last_rebuild = _last_rebuild.get(printer.id)
    if last_rebuild is not None and now - last_rebuild < REBUILD_COOLDOWN_SECONDS:
        return False

    if not printer.ip_address:
        return False

    # paho's network thread is what reconnects; once it has ended nothing will, port or no port.
    if not _network_thread_alive(client):
        return True

    # Last, because it is the only condition that costs a network round trip.
    if await check_port(printer.ip_address, PORT_MQTT):
        return True
    if printer.id not in _port_closed_noted:
        _port_closed_noted.add(printer.id)
        logger.info(
            "Printer %s (id=%s) offline and silent for %.0fs, and its MQTT port %s is not answering — "
            "leaving the reconnect to paho",
            printer.name,
            printer.id,
            silence,
            PORT_MQTT,
        )
    return False


def _network_thread_alive(client) -> bool:
    """The client's own answer; a client that cannot say is taken as retrying (the old rule)."""
    alive = getattr(client, "network_thread_alive", None)
    return bool(alive()) if callable(alive) else True


async def sweep_once() -> int:
    """One pass over the printers. Returns how many sessions were rebuilt."""
    rebuilt = 0
    async with async_session() as db:
        result = await db.execute(select(Printer).where(Printer.is_active.is_(True)).where(Printer.archived.is_(False)))
        printers = list(result.scalars().all())

    for printer in printers:
        client = printer_manager.get_client(printer.id)
        try:
            if not await should_rebuild(printer, client):
                # A printer that came back clears its cooldown, so the next
                # failure is treated on its own merits rather than being
                # suppressed by an old one.
                if client is not None and client.state.connected:
                    _last_rebuild.pop(printer.id, None)
                    _port_closed_noted.discard(printer.id)
                continue

            silence = _silence_seconds(client)
            _port_closed_noted.discard(printer.id)
            if _network_thread_alive(client):
                logger.warning(
                    "Rebuilding MQTT session for %s (id=%s, ip=%s): disconnected and silent for %.0fs, "
                    "but port %s still answers. Last connect error: %s",
                    printer.name,
                    printer.id,
                    printer.ip_address,
                    silence or 0,
                    PORT_MQTT,
                    getattr(client, "_last_connect_error", None) or "none recorded",
                )
            else:
                logger.warning(
                    "Rebuilding MQTT session for %s (id=%s, ip=%s): disconnected and silent for %.0fs, and its "
                    "MQTT network thread has stopped, so nothing would reconnect it. Last connect error: %s",
                    printer.name,
                    printer.id,
                    printer.ip_address,
                    silence or 0,
                    getattr(client, "_last_connect_error", None) or "none recorded",
                )
            _last_rebuild[printer.id] = time.time()
            if await printer_manager.connect_printer(printer):
                rebuilt += 1
            else:
                # ⚠️ Ask the NEW client, not the one captured above — the
                # rebuild replaced it, and the reason we want belongs to the
                # attempt that just failed. Five consecutive failures during a
                # fleet-wide outage said only "rebuild failed", which is the
                # one thing already obvious from the line existing at all.
                fresh = printer_manager.get_client(printer.id)
                logger.warning(
                    "MQTT session rebuild failed for %s (id=%s): %s",
                    printer.name,
                    printer.id,
                    getattr(fresh, "_last_connect_error", None) or "no refusal from the broker — connect timed out",
                )
        except Exception as exc:  # noqa: BLE001 — one bad client must not end the sweep
            logger.warning("Connection watchdog failed for printer %s: %s", printer.id, exc)

    # ⚠️ After the sweep, not before. Rebuilding a session creates a NEW client,
    # and a raw-message handler registered on the old one dies with it — so an
    # MQTT recording would stop at the first reconnect, silently, with its badge
    # still showing. This re-attaches whatever the database says should be
    # recording, and is also what starts a recording for a printer that was
    # offline when BamDude booted.
    try:
        from backend.app.services.mqtt_recorder import resume_recordings

        await resume_recordings()
    except Exception as exc:  # noqa: BLE001 — a recorder must never end the sweep
        logger.warning("Could not re-attach MQTT recordings after the sweep: %s", exc)

    return rebuilt


async def _run() -> None:
    while True:
        try:
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
            await sweep_once()
        except asyncio.CancelledError:
            # Only a cancel of this task (shutdown) ends the loop. One raised by something awaited
            # inside a sweep used to end it as well, silently, and every later recovery with it
            # (upstream #3946).
            task = asyncio.current_task()
            if task is None or task.cancelling():
                break
            logger.warning("Connection watchdog sweep was cancelled from inside; continuing")
        except Exception as exc:  # noqa: BLE001 — the sweep must outlive its own failures
            logger.warning("Connection watchdog sweep failed: %s", exc)


def start_connection_watchdog() -> None:
    """Start the sweep. Idempotent."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_run())
        logger.info(
            "Connection watchdog started (every %.0fs, grace %.0fs)",
            SWEEP_INTERVAL_SECONDS,
            SILENCE_GRACE_SECONDS,
        )


async def stop_connection_watchdog() -> None:
    """Cancel the sweep and wait for it to unwind."""
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
    _port_closed_noted.clear()
