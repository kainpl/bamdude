"""MQTT Relay Service for publishing BamDude events to external MQTT brokers.

This service enables integration with external automation systems like
Node-RED, Home Assistant, and other MQTT-based platforms.
"""

import asyncio
import json
import logging
import ssl
import threading
import time
from datetime import datetime, timezone
from typing import Any

import paho.mqtt.client as mqtt

from backend.app.services import mqtt_ha_discovery as ha_discovery
from backend.app.utils.mqtt_connect import wait_until_connected
from backend.app.utils.paho_teardown import retire_paho_client

logger = logging.getLogger(__name__)

# Internal setting: the prefixes whose Home Assistant discovery configs are still to be swept (upstream #3724).
# A fact about this installation's broker: the Git backup leaves it out.
STALE_SCOPES_SETTING = "mqtt_ha_discovery_stale_scopes"

# Fields the printer status topic takes from the same dict the REST status and the
# WebSocket send, so a subscriber reads them in the shape it already knows (#3401).
_STATUS_FIELDS_FROM_STATE = ("door_open", "active_extruder", "tray_now", "ams", "vt_tray", "hms_errors")


def carry_stale_scopes_into(path, scopes: set[tuple[str, str]]) -> None:
    """In a full restore's prepared SQLite copy: add ``scopes`` to the pairs still to sweep.

    A file in a worker thread, before the copy replaces the database or is loaded into
    PostgreSQL in the restore's one transaction (as ``failure_detection_restore`` does).
    The pairs are the broker's state, not the backup's: after the restart the relay clears
    the devices of a discovery the restored settings turn off or move, and keeps those of
    the pair they use (``configure``).
    """
    if not scopes:
        return
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (STALE_SCOPES_SETTING,)).fetchone()
        try:
            pairs = json.loads(row[0]) if row and row[0] else []
        except ValueError:
            pairs = []
        if not isinstance(pairs, list):
            pairs = []
        kept = {
            (pair[0], pair[1])
            for pair in pairs
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(p, str) for p in pair)
        }
        with conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (STALE_SCOPES_SETTING,))
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                (STALE_SCOPES_SETTING, json.dumps(sorted(kept | set(scopes)))),
            )
    finally:
        conn.close()


def configure_broker_tls(client: mqtt.Client, *, verify: bool) -> None:
    """TLS for a connection to the operator's own broker (the relay and the MQTT smart plugs).

    Unverified by default: a local Mosquitto with a self-signed certificate is the ordinary home
    setup, and it must keep working. With ``verify`` (Settings -> "Verify the broker's certificate")
    the chain and the host name are checked against the system's trusted authorities, and a broker
    that fails the check is not connected to.
    """
    if verify:
        client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        client.tls_insecure_set(False)
    else:
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)


def maintenance_alert_value(item) -> tuple[float | None, str]:
    """What has passed since a maintenance item was last done, and its unit for the alert.

    Calendar ``days``; successful ``prints`` or ``g`` of filament for a counted interval (N47,
    upstream #3086); print ``hours`` otherwise.
    """
    interval_type = getattr(item, "interval_type", None) or "hours"
    if interval_type == "days":
        return item.days_since_maintenance, "days"
    if interval_type in ("prints", "grams"):
        return item.count_since_maintenance, "prints" if interval_type == "prints" else "g"
    return item.hours_since_maintenance, "hours"


class MQTTRelayService:
    """Publishes BamDude events to an external MQTT broker."""

    # Minimum interval between status updates per printer (seconds)
    STATUS_THROTTLE_SECONDS = 1.0

    def __init__(self):
        self.client: mqtt.Client | None = None
        self.enabled = False
        self.connected = False
        self.topic_prefix = "bamdude"
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._broker = ""
        self._port = 1883
        self._last_printer_status: dict[int, float] = {}  # printer_id -> last publish timestamp
        self._last_printer_connected: dict[int, bool] = {}  # printer_id -> `connected` in the last publish
        self._last_status_payload: dict[int, dict] = {}
        self._smart_plug_service = None  # Lazy import to avoid circular dependency
        self._settings: dict = {}  # Store settings for smart plug service
        self._disconnection_event: threading.Event | None = None
        # Home Assistant MQTT discovery (upstream #3724)
        self.ha_discovery_enabled = False
        self.ha_discovery_prefix = ha_discovery.DEFAULT_DISCOVERY_PREFIX
        self._external_url = ""
        # What the last configure() applied: the same settings again leave the connection alone.
        self._applied: tuple | None = None
        # Counts successful connects: a sweep releases its prefixes only when its
        # connection lasted the whole sweep.
        self._connects = 0
        # Guards the four below: the paho thread reads and writes them too.
        self._discovery_lock = threading.Lock()
        self._discovery_sent: dict[str, dict] = {}  # discovery topic -> the config published on it
        # Our retained configs as the broker holds them, which is what is left
        # of them after a restart: cleared along with _discovery_sent.
        self._discovery_seen: set[str] = set()
        self._discovery_signatures: dict[str, tuple] = {}  # printer serial -> what its configs were built from
        # (discovery prefix, topic prefix) pairs whose configs must go: published
        # under prefixes that are no longer in use, possibly while the broker was
        # unreachable. Swept on the next connect and released once a sweep has run
        # its course; kept in the settings table so a restart before the broker is
        # back does not forget them.
        self._stale_scopes: set[tuple[str, str]] = set()
        self._stale_scopes_loaded = False
        # A full restore carried the pairs into the database that replaces this one (hold_stale_scopes_row).
        self._stale_scopes_row_held = False

    async def configure(self, settings: dict) -> bool:
        """Configure MQTT connection from settings.

        Returns True if connection was successful or MQTT is disabled.
        """
        enabled = bool(settings.get("mqtt_enabled", False))
        topic_prefix = settings.get("mqtt_topic_prefix", "bamdude")
        discovery_prefix = ha_discovery.normalize_prefix(
            settings.get("mqtt_ha_discovery_prefix"), ha_discovery.DEFAULT_DISCOVERY_PREFIX
        )
        discovery_enabled = bool(enabled and settings.get("mqtt_ha_discovery_enabled", False))
        if discovery_enabled and ha_discovery.normalize_prefix(topic_prefix) == discovery_prefix:
            # The settings route refuses this; a hand-edited value must not put
            # printer status under Home Assistant's discovery topics.
            logger.warning(
                "Home Assistant discovery is off: the topic prefix and the discovery prefix are both %r",
                discovery_prefix,
            )
            discovery_enabled = False

        # What Home Assistant was told so far is wrong from here on: clear it
        # over the connection that is still up, before the prefixes change.
        if not self._stale_scopes_loaded:
            loaded = await self._load_stale_scopes()
            with self._discovery_lock:
                self._stale_scopes |= loaded
            self._stale_scopes_loaded = True
        with self._discovery_lock:
            stale_before = set(self._stale_scopes)
        old_scope = (self.ha_discovery_prefix, self.topic_prefix)
        if self.ha_discovery_enabled and (not discovery_enabled or (discovery_prefix, topic_prefix) != old_scope):
            await self._clear_discovery()
            # The clear above reaches nothing while the broker is down: sweep
            # the old prefixes once it is back.
            with self._discovery_lock:
                self._stale_scopes.add(old_scope)
        # Back to prefixes used before: what is there now is ours to keep.
        if discovery_enabled:
            with self._discovery_lock:
                self._stale_scopes.discard((discovery_prefix, topic_prefix))
        with self._discovery_lock:
            scopes_changed = self._stale_scopes != stale_before
        if scopes_changed:
            await self._save_stale_scopes()

        applied = (
            enabled,
            settings.get("mqtt_broker", ""),
            settings.get("mqtt_port", 1883),
            settings.get("mqtt_username", ""),
            settings.get("mqtt_password", ""),
            topic_prefix,
            bool(settings.get("mqtt_use_tls", False)),
            bool(settings.get("mqtt_tls_verify", False)),
            discovery_enabled,
            discovery_prefix,
        )
        unchanged = applied == self._applied and self.client is not None and self.connected
        self._applied = applied

        self._loop = asyncio.get_running_loop()
        self.enabled = enabled
        self.ha_discovery_enabled = discovery_enabled
        self.ha_discovery_prefix = discovery_prefix
        self.set_external_url(settings.get("external_url"))
        self._settings = settings  # Store for smart plug service

        # Panda Breath heaters (upstream #1466) use this broker too and decide on their own
        # whether to connect: told on every path, before the early return below — turning
        # them on or off changes nothing the relay's own connection depends on.
        await self._configure_panda_breath(settings)

        if unchanged:
            # Nothing the connection depends on changed (a restore or a reset that
            # wrote the same values): reconnecting would only drop the bridge
            # offline, flap every Home Assistant entity and lose what is in flight.
            return True

        if not self.enabled:
            await self.disconnect()
            # Also configure smart plug service (will disable it)
            await self._configure_smart_plug_service(settings)
            logger.info("MQTT relay disabled")
            return True

        broker = settings.get("mqtt_broker", "")
        port = settings.get("mqtt_port", 1883)
        username = settings.get("mqtt_username", "")
        password = settings.get("mqtt_password", "")
        self.topic_prefix = topic_prefix
        use_tls = settings.get("mqtt_use_tls", False)
        self._tls_verify = bool(settings.get("mqtt_tls_verify", False))

        if not broker:
            logger.warning("MQTT enabled but no broker configured")
            return False

        # Store for status endpoint
        self._broker = broker
        self._port = port

        # Disconnect existing connection if settings changed
        if self.client:
            await self.disconnect()

        # Create and connect client
        result = await self._connect(broker, port, username, password, use_tls)

        # Configure smart plug service with same settings
        await self._configure_smart_plug_service(settings)

        return result

    def set_external_url(self, url: str | None):
        """The link on the Home Assistant devices (upstream #3724): taken without reconnecting.

        It only goes into the discovery configs, whose signature includes it, so each
        printer's next status publishes them again with the new link.
        """
        self._external_url = (url or "").strip()

    async def _configure_smart_plug_service(self, settings: dict):
        """Configure the MQTT smart plug service with the same broker settings."""
        try:
            if self._smart_plug_service is None:
                from backend.app.services.mqtt_smart_plug import mqtt_smart_plug_service

                self._smart_plug_service = mqtt_smart_plug_service

            await self._smart_plug_service.configure(settings)
        except Exception as e:
            logger.error("Failed to configure MQTT smart plug service: %s", e)

    @staticmethod
    async def _configure_panda_breath(settings: dict):
        try:
            from backend.app.services.panda_breath import panda_breath_service

            await panda_breath_service.configure(settings)
        except Exception as e:
            logger.error("Failed to configure Panda Breath: %s", e)

    @property
    def smart_plug_service(self):
        """Get the MQTT smart plug service instance."""
        if self._smart_plug_service is None:
            from backend.app.services.mqtt_smart_plug import mqtt_smart_plug_service

            self._smart_plug_service = mqtt_smart_plug_service
        return self._smart_plug_service

    async def _connect(self, broker: str, port: int, username: str, password: str, use_tls: bool) -> bool:
        """Establish MQTT connection."""
        try:
            # Create client with callback API version 2 (use MQTTv311 for broader compatibility)
            self.client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=f"bamdude-{id(self)}",
                protocol=mqtt.MQTTv311,
            )

            # Set up callbacks
            self.client.on_connect = self._on_connect
            self.client.on_disconnect = self._on_disconnect
            self.client.on_message = self._on_message

            # The broker publishes this for us when the connection is lost without a clean
            # disconnect (a crash, a cut cable): the retained service status must not stay "online".
            self.client.will_set(
                f"{self.topic_prefix}/status",
                json.dumps({"status": "offline", "timestamp": datetime.now(timezone.utc).isoformat()}),
                qos=1,
                retain=True,
            )

            # Configure authentication
            if username:
                self.client.username_pw_set(username, password)

            if use_tls:
                configure_broker_tls(self.client, verify=getattr(self, "_tls_verify", False))

            # Run connect_async in thread pool with timeout to avoid blocking
            # on unreachable brokers (connect_async does synchronous socket creation)
            try:
                await asyncio.wait_for(asyncio.to_thread(self.client.connect_async, broker, port, 60), timeout=3.0)
            except TimeoutError:
                logger.warning("MQTT relay connection to %s:%s timed out", broker, port)
                return False

            self.client.loop_start()

            # Wait briefly for connection callback
            await wait_until_connected(lambda: self.connected)

            if self.connected:
                logger.info("MQTT relay connected to %s:%s", broker, port)
                # Publish online status
                self._publish_status("online")
                return True
            else:
                logger.warning("MQTT relay connection pending to %s:%s", broker, port)
                return True  # Connection is async, may succeed later

        except Exception as e:
            logger.error("MQTT relay connection failed: %s", e)
            self.connected = False
            return False

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: dict,
        reason_code: int | mqtt.ReasonCode,
        properties: mqtt.Properties | None = None,
    ):
        """Callback when connected to broker."""
        # Handle both MQTTv311 (int) and MQTTv5 (ReasonCode) return codes
        rc = reason_code if isinstance(reason_code, int) else reason_code.value
        if rc == 0:
            self.connected = True
            self._connects += 1
            logger.info("MQTT relay connected successfully")
            # Publish online status
            self._publish_status("online")
            self.publish_plate_clear_snapshot()
            # Here rather than once after connecting: paho reconnects on its
            # own, and a broker that restarted has lost the subscriptions.
            self._subscribe_discovery(client)
            if self.ha_discovery_enabled:
                self._resend_discovery()
        else:
            self.connected = False
            logger.error("MQTT relay connection failed: %s", reason_code)

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags_or_rc: dict | int | mqtt.ReasonCode,
        reason_code: int | mqtt.ReasonCode | None = None,
        properties: mqtt.Properties | None = None,
    ):
        """Callback when disconnected from broker."""
        self.connected = False
        # Handle both MQTTv311 (rc as 3rd param) and MQTTv5 (flags, rc, props)
        rc = reason_code if reason_code is not None else flags_or_rc
        rc_val = rc if isinstance(rc, int) else getattr(rc, "value", 0)
        if rc_val != 0:
            logger.warning("MQTT relay disconnected: %s", rc)
        else:
            logger.info("MQTT relay disconnected cleanly")
        if self._disconnection_event:
            self._disconnection_event.set()

    async def disconnect(self, timeout: float = 0):
        """Disconnect from MQTT broker."""
        if self.client:
            try:
                # Publish offline status before disconnecting
                self._publish_status("offline")
                self._disconnection_event = threading.Event()
                self.client.disconnect()
                await asyncio.to_thread(self._disconnection_event.wait, timeout=timeout)
                # Not loop_stop(): its join has no bound, and a wedged broker
                # would keep the process from exiting (upstream #3068).
                retire_paho_client(self.client, "relay")
            except Exception as e:
                logger.debug("MQTT disconnect error (ignored): %s", e)
            finally:
                self.client = None
                self.connected = False

    def _publish_status(self, status: str):
        """Publish BamDude status (online/offline)."""
        self._publish(
            f"{self.topic_prefix}/status",
            {"status": status, "timestamp": datetime.now(timezone.utc).isoformat()},
            retain=True,
        )

    def _publish(self, topic: str, payload: dict, retain: bool = False):
        """Publish message to MQTT broker."""
        if not self.client or not self.connected:
            return

        try:
            with self._lock:
                self.client.publish(topic, json.dumps(payload, default=str), qos=1, retain=retain)
        except Exception as e:
            logger.debug("MQTT publish error: %s", e)

    # =========================================================================
    # Home Assistant discovery (upstream #3724)
    # =========================================================================

    def _publish_clear(self, topic: str):
        """Remove a retained message: an empty retained payload on its topic."""
        if not self.client or not self.connected:
            return None
        try:
            with self._lock:
                return self.client.publish(topic, b"", qos=1, retain=True)
        except Exception as e:
            logger.debug("MQTT publish error: %s", e)
            return None

    # How long a prefix that is only swept stays subscribed: long enough for the
    # broker to send its retained configs.
    SWEEP_SECONDS = 10.0

    def _sweep_scopes(self) -> set[tuple[str, str]]:
        """The (discovery prefix, topic prefix) pairs whose configs of ours must go.

        Only prefixes given up here (``configure``): an installation that never
        turned discovery on subscribes to nothing of Home Assistant's, so it
        neither touches another installation's devices nor meets a broker ACL
        that refuses the subscription.
        """
        with self._discovery_lock:
            return set(self._stale_scopes)

    def _subscribe_discovery(self, client: mqtt.Client):
        """Subscribe to what discovery reads, and to the configs to sweep.

        The retained configs come with the subscription. After a while the
        sweep is over: a prefix that was only swept is unsubscribed again (with
        discovery off there is no reason to keep receiving every device config
        other integrations keep on the broker), and the swept pairs are released.
        """
        stale = self._sweep_scopes()
        active = {self.ha_discovery_prefix} if self.ha_discovery_enabled else set()
        sweep_only = {prefix for prefix, _ in stale} - active
        topics = [(f"{prefix}/device/+/config", 1) for prefix in sorted(active | sweep_only)]
        if self.ha_discovery_enabled:
            topics.append((f"{self.ha_discovery_prefix}/status", 1))
        if not topics:
            return
        try:
            client.subscribe(topics)
        except Exception as e:
            logger.debug("MQTT discovery subscribe error: %s", e)
            return
        if stale:
            timer = threading.Timer(
                self.SWEEP_SECONDS,
                self._end_sweep,
                args=(client, self._connects, [f"{prefix}/device/+/config" for prefix in sorted(sweep_only)], stale),
            )
            timer.daemon = True
            timer.start()

    def _end_sweep(self, client: mqtt.Client, connects: int, topics: list[str], swept: set[tuple[str, str]]):
        # Another connection since (paho reconnects the same client on its own): its
        # own sweep holds these subscriptions now and ends them, and its retained
        # configs may still be on the way.
        if client is not self.client or connects != self._connects:
            return
        active = f"{self.ha_discovery_prefix}/device/+/config" if self.ha_discovery_enabled else None
        topics = [topic for topic in topics if topic != active]
        try:
            if topics:
                client.unsubscribe(topics)
        except Exception as e:
            logger.debug("MQTT discovery unsubscribe error: %s", e)
        # Every retained config of ours under these pairs came with the
        # subscription and was cleared: they are done. Not when the connection
        # dropped meanwhile: the next connect sweeps them again.
        if not self.connected:
            return
        with self._discovery_lock:
            remaining = self._stale_scopes - swept
            released = remaining != self._stale_scopes
            self._stale_scopes = remaining
        if released and self._loop is not None and not self._loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(self._save_stale_scopes(), self._loop)
            except RuntimeError as e:
                logger.debug("Could not store the swept Home Assistant discovery prefixes: %s", e)

    def _on_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage):
        """Home Assistant's birth message, and retained discovery configs of ours."""
        try:
            topic = message.topic
            if self.ha_discovery_enabled and topic == f"{self.ha_discovery_prefix}/status":
                # Home Assistant (re)started and has forgotten every device.
                if message.payload.decode("utf-8", errors="replace").strip() == "online":
                    self._resend_discovery()
                return
            if not topic.endswith("/config") or "/device/" not in topic:
                return
            discovery_prefix = topic[: topic.rindex("/device/")]
            if ha_discovery.device_id_from_topic(discovery_prefix, topic) is None:
                return
            if not message.payload:
                with self._discovery_lock:
                    self._discovery_seen.discard(topic)
                return
            config = json.loads(message.payload)
            # Whose it is, from what it reads: <topic prefix>/printers/<serial>/status.
            # A BamDude with another topic prefix reads other topics.
            state_topic = config.get("state_topic") if isinstance(config, dict) else None
            if (
                not isinstance(state_topic, str)
                or not state_topic.endswith("/status")
                or "/printers/" not in state_topic
            ):
                return
            topic_prefix, serial = state_topic[: -len("/status")].rsplit("/printers/", 1)
            if not serial or "/" in serial:
                return

            if (discovery_prefix, topic_prefix) in self._sweep_scopes():
                self._publish_clear(topic)
                with self._discovery_lock:
                    self._discovery_seen.discard(topic)
                return
            if not self.ha_discovery_enabled or (discovery_prefix, topic_prefix) != (
                self.ha_discovery_prefix,
                self.topic_prefix,
            ):
                return
            with self._discovery_lock:
                self._discovery_seen.add(topic)
                if topic in self._discovery_sent:
                    return
                # Left from before a restart, and its printer may have been
                # announced already: have the next status compare again, so an
                # AMS that went meanwhile is cleared.
                self._discovery_signatures.clear()
            # Possibly a printer deleted while the broker was unreachable, which
            # no status will ever come for: ask the database.
            if self._loop is not None and not self._loop.is_closed():
                asyncio.run_coroutine_threadsafe(self._clear_if_orphaned(topic, serial), self._loop)
        except Exception as e:
            logger.debug("MQTT discovery message ignored: %s", e)

    @staticmethod
    async def _load_stale_scopes() -> set[tuple[str, str]]:
        try:
            from sqlalchemy import select

            from backend.app.core import database
            from backend.app.models.settings import Settings

            async with database.async_session() as db:
                value = await db.scalar(select(Settings.value).where(Settings.key == STALE_SCOPES_SETTING))
            pairs = json.loads(value) if value else []
            return {
                (str(pair[0]), str(pair[1]))
                for pair in pairs
                if isinstance(pair, list) and len(pair) == 2 and all(isinstance(p, str) for p in pair)
            }
        except Exception as e:
            logger.debug("Could not read the stale Home Assistant discovery prefixes: %s", e)
            return set()

    async def _save_stale_scopes(self):
        if self._stale_scopes_row_held:
            return
        try:
            from backend.app.core import database
            from backend.app.core.db_dialect import upsert_setting
            from backend.app.models.settings import Settings

            with self._discovery_lock:
                value = json.dumps(sorted(self._stale_scopes))
            async with database.async_session() as db:
                await upsert_setting(db, Settings, STALE_SCOPES_SETTING, value)
                await db.commit()
        except Exception as e:
            logger.debug("Could not store the stale Home Assistant discovery prefixes: %s", e)

    @staticmethod
    async def _printer_exists(serial: str) -> bool | None:
        """Whether a printer with this serial is in the database; None if it can't be told.

        The serial is read from a config of ours, which carries it as the printer record held it:
        compared as it is. A printer whose serial was edited no longer owns the old config.
        """
        try:
            from sqlalchemy import func, select

            from backend.app.core import database
            from backend.app.models.printer import Printer

            async with database.async_session() as db:
                count = await db.scalar(
                    select(func.count()).select_from(Printer).where(Printer.serial_number == serial)
                )
            return bool(count)
        except Exception as e:
            logger.debug("Could not look up printer %s: %s", serial, e)
            return None

    async def _clear_if_orphaned(self, topic: str, serial: str):
        """Clear a retained config of ours whose printer is not in the database."""
        if await self._printer_exists(serial) is not False:
            return
        with self._discovery_lock:
            if topic in self._discovery_sent:
                return
            self._discovery_seen.discard(topic)
        logger.info("Removing the Home Assistant discovery config of deleted printer %s", serial)
        self._publish_clear(topic)

    def _resend_discovery(self):
        """Publish every discovery config again, as it was last published."""
        with self._discovery_lock:
            configs = list(self._discovery_sent.items())
        for topic, config in configs:
            self._publish(topic, config, retain=True)

    async def _clear_discovery(self, printer_serial: str | None = None):
        """Remove our discovery configs from the broker, so Home Assistant drops
        the devices: all of them, or one printer's with its AMS units."""
        await self._publish_clears(self._forget_discovery(printer_serial))

    def _forget_discovery(self, printer_serial: str | None = None) -> list[str]:
        """Forget our discovery configs, all or one printer's, so nothing announces
        them again; returns their topics to clear, AMS units before their printer."""
        prefix = self.ha_discovery_prefix
        with self._discovery_lock:
            topics = set(self._discovery_sent) | self._discovery_seen
            if printer_serial is not None:
                # Also when nothing is known of it: its config may be on the
                # broker from before a restart, the subscription not answered yet.
                topics.add(ha_discovery.discovery_topic(prefix, ha_discovery.printer_device_id(printer_serial)))
                topics = {
                    topic
                    for topic in topics
                    if ha_discovery.belongs_to_printer(
                        ha_discovery.device_id_from_topic(prefix, topic) or "", printer_serial
                    )
                }
                self._discovery_signatures.pop(printer_serial, None)
            else:
                self._discovery_signatures.clear()
            for topic in topics:
                self._discovery_sent.pop(topic, None)
                self._discovery_seen.discard(topic)
        # AMS units before their printer, so no device is left pointing at one that is gone.
        return sorted(topics, key=len, reverse=True)

    async def _publish_clears(self, topics: list[str]):
        pending = [self._publish_clear(topic) for topic in topics]
        pending = [info for info in pending if info is not None]
        if not pending:
            return

        def wait():
            # configure() disconnects right after this: let the broker have them first.
            deadline = time.monotonic() + 2.0
            for info in pending:
                try:
                    info.wait_for_publish(timeout=max(0.0, deadline - time.monotonic()))
                except Exception:
                    return

        await asyncio.to_thread(wait)

    async def _sync_discovery(
        self,
        printer_name: str,
        printer_serial: str,
        printer_model: str | None,
        snapshot: dict,
        temperatures: dict | None,
    ):
        """Publish a printer's discovery configs when they are new or have changed.

        Called with every status: a rename, a firmware update and an AMS added
        or removed all change what the configs are built from. An AMS that is
        gone has its config cleared.
        """
        units = snapshot.get("ams") or []
        signature = (
            self.ha_discovery_prefix,
            self.topic_prefix,
            self._external_url,
            printer_name,
            printer_model,
            snapshot.get("firmware_version"),
            "nozzle_2" in (temperatures or {}),
            tuple(
                (
                    unit.get("id"),
                    unit.get("is_ams_ht"),
                    unit.get("module_type"),
                    unit.get("ams_type"),
                    unit.get("serial_number"),
                    unit.get("sw_ver"),
                    tuple(tray.get("id") for tray in unit.get("tray") or []),
                )
                for unit in units
            ),
            tuple(tray.get("id") for tray in snapshot.get("vt_tray") or []),
        )
        with self._discovery_lock:
            if self._discovery_signatures.get(printer_serial) == signature:
                return

        configs = ha_discovery.build_configs(
            discovery_prefix=self.ha_discovery_prefix,
            topic_prefix=self.topic_prefix,
            serial=printer_serial,
            name=printer_name,
            model=printer_model,
            snapshot=snapshot,
            temperatures=temperatures,
            external_url=self._external_url or None,
        )
        with self._discovery_lock:
            self._discovery_signatures[printer_serial] = signature
            changed = {topic: config for topic, config in configs.items() if self._discovery_sent.get(topic) != config}
            gone = [
                topic
                for topic in set(self._discovery_sent) | self._discovery_seen
                if topic not in configs
                and ha_discovery.belongs_to_printer(
                    ha_discovery.device_id_from_topic(self.ha_discovery_prefix, topic) or "", printer_serial
                )
            ]
            self._discovery_sent.update(changed)
            for topic in gone:
                self._discovery_sent.pop(topic, None)
                self._discovery_seen.discard(topic)
        # The printer first: its AMS units name it as their via_device.
        for topic, config in changed.items():
            self._publish(topic, config, retain=True)
        for topic in gone:
            self._publish_clear(topic)

    def forget_printer(self, printer_serial: str) -> list[str]:
        """A printer was deleted: forget it and its AMS units, so no reconnect and no
        Home Assistant restart announces them again. Returns the topics to clear
        (``clear_forgotten``); synchronous, so it cannot be cut short. Whatever is not
        cleared then is cleared when it arrives over the next connection's
        subscription and its printer is not in the database (_on_message).
        """
        if not self.ha_discovery_enabled:
            return []
        return self._forget_discovery(printer_serial)

    async def clear_forgotten(self, topics: list[str]):
        """Clear what ``forget_printer`` returned: Home Assistant drops the devices.

        A topic published again meanwhile (a printer added back with the same
        serial number) is that printer's now and stays.
        """
        with self._discovery_lock:
            topics = [topic for topic in topics if topic not in self._discovery_sent]
        await self._publish_clears(topics)

    def hold_stale_scopes_row(self, held: bool):
        """While held, the pairs still to sweep are not stored.

        A full restore holds the row from just before the database is replaced to the
        restart: the restored database carries the pairs (``carry_stale_scopes_into``),
        and a sweep or a configure() of this process would write its own over them.
        Released when the restore failed and the database stands as it was.
        """
        self._stale_scopes_row_held = held

    async def scopes_to_carry(self) -> set[tuple[str, str]]:
        """The pairs a full restore must keep sweeping: those still to sweep (stored and
        in memory), and the pair in use. The restored database's own row says nothing
        of what this broker holds: a backup from before discovery was turned on has none.
        """
        scopes = await self._load_stale_scopes()
        with self._discovery_lock:
            scopes |= self._stale_scopes
        if self.ha_discovery_enabled:
            scopes.add((self.ha_discovery_prefix, self.topic_prefix))
        return scopes

    def get_status(self) -> dict:
        """Get current MQTT relay status for API."""
        return {
            "enabled": self.enabled,
            "connected": self.connected,
            "broker": self._broker if self.enabled else "",
            "port": self._port if self.enabled else 0,
            "topic_prefix": self.topic_prefix,
        }

    # =========================================================================
    # Printer Events
    # =========================================================================

    async def on_printer_status(
        self,
        printer_id: int,
        state: Any,
        printer_name: str,
        printer_serial: str,
        awaiting_plate_clear: bool = False,
        force: bool = False,
        printer_model: str | None = None,
    ):
        """Publish printer status change (throttled to 1 update/sec per printer).

        A change of ``connected`` is never throttled: the update that says a printer
        dropped is retained, and held back it would leave the previous status
        standing for as long as the printer stays quiet (#3401).
        """
        if not self.enabled or not self.connected:
            return

        # Throttle status updates to avoid flooding MQTT broker
        now = time.time()
        last_publish = self._last_printer_status.get(printer_id, 0)
        last_connected = self._last_printer_connected.get(printer_id)
        connected_changed = last_connected is not None and last_connected != state.connected
        if not force and not connected_changed and now - last_publish < self.STATUS_THROTTLE_SECONDS:
            return  # Skip this update, too soon since last publish
        self._last_printer_status[printer_id] = now
        self._last_printer_connected[printer_id] = state.connected

        from backend.app.services.printer_manager import printer_manager, printer_state_to_dict

        # Ours: the AMS drying targets, as REST and the WebSocket pass them — upstream's call has none,
        # so during a cycle BamDude started the unit showed no filament or target (owner 2026-11-27).
        snapshot = printer_state_to_dict(
            state, printer_id, printer_model, drying_targets=printer_manager.get_drying_targets(printer_id)
        )

        # Build status payload from PrinterState
        payload = {
            "printer_id": printer_id,
            "printer_name": printer_name,
            "printer_serial": printer_serial,
            # For the device Home Assistant discovery describes (upstream #3724).
            "model": printer_model,
            "firmware_version": snapshot["firmware_version"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "connected": state.connected,
            "state": state.state,
            # What the printer is doing within that state, as the printer card names it.
            "stg_cur_name": snapshot["stg_cur_name"],
            "progress": state.progress,
            "remaining_time": state.remaining_time,
            "layer_num": state.layer_num,
            "total_layers": state.total_layers,
            "current_print": state.current_print,
            "subtask_name": state.subtask_name,
            "gcode_file": state.gcode_file,
            "temperatures": state.temperatures,
            "wifi_signal": state.wifi_signal,
            "chamber_light": state.chamber_light,
            "speed_level": state.speed_level,
            "cooling_fan_speed": state.cooling_fan_speed,
            "big_fan1_speed": state.big_fan1_speed,
            "big_fan2_speed": state.big_fan2_speed,
            "heatbreak_fan_speed": state.heatbreak_fan_speed,
            "left_aux_fan_speed": (getattr(state, "airduct_parts", {}) or {}).get(10, {}).get("state"),
            "exhaust_fan_present": (3 in state.airduct_parts) if getattr(state, "airduct_parts", None) else None,
            **{field: snapshot[field] for field in _STATUS_FIELDS_FROM_STATE},
            "awaiting_plate_clear": awaiting_plate_clear,
        }

        self._last_status_payload[printer_id] = payload

        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/status",
            payload,
            retain=True,
        )

        # Only once the printer has reported: before that its AMS units are not
        # known, and Home Assistant would be told of a printer without any.
        if self.ha_discovery_enabled and state.connected and state.state != "unknown":
            try:
                await self._sync_discovery(printer_name, printer_serial, printer_model, snapshot, state.temperatures)
            except Exception as e:
                logger.warning("Home Assistant discovery failed for printer %s: %s", printer_serial, e)

    async def on_plate_clear_state(self, printer_id: int, printer_name: str, printer_serial: str, awaiting: bool):
        if not self.enabled or not self.connected:
            return
        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/plate_clear",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "awaiting": awaiting,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
            retain=True,
        )
        status = self._last_status_payload.get(printer_id)
        if status is not None:
            status = {**status, "awaiting_plate_clear": awaiting, "timestamp": datetime.now(timezone.utc).isoformat()}
            self._last_status_payload[printer_id] = status
            self._publish(f"{self.topic_prefix}/printers/{printer_serial}/status", status, retain=True)

    def publish_plate_clear_snapshot(self):
        """Republish retained gate states after startup/reconnect, including offline printers."""
        if not self.enabled or not self.connected:
            return
        from backend.app.services.printer_manager import printer_manager

        for printer_id, info in list(printer_manager._printer_info.items()):
            awaiting = printer_manager.is_awaiting_plate_clear(printer_id)
            self._publish(
                f"{self.topic_prefix}/printers/{info.serial_number}/plate_clear",
                {
                    "printer_id": printer_id,
                    "printer_name": info.name,
                    "printer_serial": info.serial_number,
                    "awaiting": awaiting,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
                retain=True,
            )

    async def on_printer_online(self, printer_id: int, printer_name: str, printer_serial: str):
        """Publish printer came online event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/online",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_printer_offline(self, printer_id: int, printer_name: str, printer_serial: str):
        """Publish printer went offline event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/offline",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_print_start(
        self,
        printer_id: int,
        printer_name: str,
        printer_serial: str,
        filename: str,
        subtask_name: str,
    ):
        """Publish print started event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/print/started",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "filename": filename,
                "subtask_name": subtask_name,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_print_complete(
        self,
        printer_id: int,
        printer_name: str,
        printer_serial: str,
        filename: str,
        subtask_name: str,
        status: str,
    ):
        """Publish print completed event."""
        if not self.enabled or not self.connected:
            return

        # Determine topic based on status
        if status == "completed":
            topic = f"{self.topic_prefix}/printers/{printer_serial}/print/completed"
        else:
            topic = f"{self.topic_prefix}/printers/{printer_serial}/print/failed"

        self._publish(
            topic,
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "filename": filename,
                "subtask_name": subtask_name,
                "status": status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_ams_change(
        self,
        printer_id: int,
        printer_name: str,
        printer_serial: str,
        ams_data: list,
    ):
        """Publish AMS filament change event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/ams/changed",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "ams_units": ams_data,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_printer_error(
        self,
        printer_id: int,
        printer_name: str,
        printer_serial: str,
        errors: list,
    ):
        """Publish printer HMS error event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/printers/{printer_serial}/error",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "errors": errors,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    # =========================================================================
    # Print Queue Events
    # =========================================================================

    async def on_queue_job_added(
        self,
        job_id: int,
        filename: str,
        printer_id: int | None,
        printer_name: str | None,
    ):
        """Publish job added to queue event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/queue/job_added",
            {
                "job_id": job_id,
                "filename": filename,
                "printer_id": printer_id,
                "printer_name": printer_name,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_queue_jobs_added(self, item_ids: list[int]) -> None:
        """Publish ``queue/job_added`` for committed printer-queue rows (see ``queue_job_relay``).

        Each row is read here, after its commit: the file name is the archive's, else the library
        file's, else -- a job whose original rows are gone, first-class since m173 -- the name its own
        captured snapshot was queued under (G03 D7.3). A row that is gone again by now is skipped.

        A calibration print is the wizard's own job, not work somebody queued: it is not announced
        (G03 D7.3 -- skipped rather than marked, the smaller change to a published payload). Never raises.
        """
        if not item_ids or not self.enabled or not self.connected:
            return
        try:
            from contextlib import suppress

            from sqlalchemy import select

            from backend.app.core.database import async_session
            from backend.app.models.archive import PrintArchive
            from backend.app.models.library import LibraryFile
            from backend.app.models.print_queue import PrintQueueItem
            from backend.app.models.printer import Printer
            from backend.app.models.queue_source import QueueSource
            from backend.app.services.queue_source_descriptor import stored_descriptor
            from backend.app.services.source_io import SourceUnavailable

            async with async_session() as db:
                rows = (
                    await db.execute(
                        select(
                            PrintQueueItem.id,
                            PrintQueueItem.queue_id,
                            PrintArchive.filename,
                            LibraryFile.filename,
                            Printer.name,
                            QueueSource,
                            PrintQueueItem.source_snapshot,
                        )
                        .outerjoin(PrintArchive, PrintArchive.id == PrintQueueItem.archive_id)
                        .outerjoin(LibraryFile, LibraryFile.id == PrintQueueItem.library_file_id)
                        .outerjoin(Printer, Printer.id == PrintQueueItem.queue_id)
                        .outerjoin(QueueSource, QueueSource.id == PrintQueueItem.queue_source_id)
                        .where(PrintQueueItem.id.in_(item_ids), PrintQueueItem.is_calibration.is_(False))
                        .order_by(PrintQueueItem.id)
                    )
                ).all()
            for job_id, printer_id, archive_name, library_name, printer_name, source, snapshot in rows:
                filename = archive_name or library_name or ""
                if not filename and source is not None:
                    from backend.app.services.filament_intake import source_display_filename

                    # ``source_display_filename`` refuses the object's hash: an unreadable snapshot names nothing.
                    with suppress(SourceUnavailable):
                        filename = source_display_filename(stored_descriptor(source, snapshot))
                await self.on_queue_job_added(
                    job_id=job_id,
                    filename=filename,
                    printer_id=printer_id,
                    printer_name=printer_name,
                )
        except Exception as e:  # noqa: BLE001 -- the jobs are queued; announcing never undoes that
            logger.debug("MQTT relay: queued jobs not published: %s", e)

    async def on_queue_job_started(
        self,
        job_id: int,
        filename: str,
        printer_id: int,
        printer_name: str,
        printer_serial: str,
    ):
        """Publish queued job started printing event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/queue/job_started",
            {
                "job_id": job_id,
                "filename": filename,
                "printer_id": printer_id,
                "printer_name": printer_name,
                "printer_serial": printer_serial,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_queue_job_completed(
        self,
        job_id: int,
        filename: str,
        printer_id: int,
        printer_name: str,
        status: str,
    ):
        """Publish queued job finished event."""
        if not self.enabled or not self.connected:
            return

        topic = (
            f"{self.topic_prefix}/queue/job_completed"
            if status == "completed"
            else f"{self.topic_prefix}/queue/job_failed"
        )

        self._publish(
            topic,
            {
                "job_id": job_id,
                "filename": filename,
                "printer_id": printer_id,
                "printer_name": printer_name,
                "status": status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    # =========================================================================
    # Maintenance Events
    # =========================================================================

    async def on_maintenance_alert(
        self,
        printer_id: int,
        printer_name: str,
        maintenance_type: str,
        current_value: float | None,
        threshold: float | None,
        unit: str = "hours",
    ):
        """Publish maintenance alert triggered event.

        ``current_value`` is what has passed since the item was last done and ``threshold`` its
        interval, both in ``unit``: "hours" of printing, calendar "days", successful "prints" or
        "g" of filament (N47).
        """
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/maintenance/alert",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "maintenance_type": maintenance_type,
                "current_value": current_value,
                "threshold": threshold,
                "unit": unit,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_maintenance_items_due(self, printer_id: int, printer_name: str, items) -> None:
        """One ``maintenance/alert`` per item of a maintenance overview that is due or close to it.

        Every place that sends the maintenance-due notification calls this with the same items, so
        the alert carries the figures the notification was decided on. Never raises.
        """
        if not self.enabled or not self.connected:
            return
        for item in items:
            try:
                current_value, unit = maintenance_alert_value(item)
                await self.on_maintenance_alert(
                    printer_id=printer_id,
                    printer_name=printer_name,
                    maintenance_type=item.maintenance_type_name,
                    current_value=current_value,
                    threshold=item.interval_hours,
                    unit=unit,
                )
            except Exception as e:  # noqa: BLE001 -- a relay failure never costs the caller its work
                logger.debug("MQTT relay: maintenance alert not published: %s", e)

    async def on_maintenance_reset(
        self,
        printer_id: int,
        printer_name: str,
        maintenance_type: str,
    ):
        """Publish maintenance counter reset event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/maintenance/reset",
            {
                "printer_id": printer_id,
                "printer_name": printer_name,
                "maintenance_type": maintenance_type,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    # =========================================================================
    # Archive Events
    # =========================================================================

    async def on_archive_created(
        self,
        archive_id: int,
        print_name: str,
        printer_name: str,
        status: str,
    ):
        """Publish print archived event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/archive/created",
            {
                "archive_id": archive_id,
                "print_name": print_name,
                "printer_name": printer_name,
                "status": status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_archive_updated(
        self,
        archive_id: int,
        print_name: str,
        status: str,
    ):
        """Publish archive record updated event."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/archive/updated",
            {
                "archive_id": archive_id,
                "print_name": print_name,
                "status": status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_reconciled_prints(self, printer_id: int, archive_ids: list[int]) -> None:
        """Publish the end of prints the start-up sweep closed (they ended while BamDude was down).

        The live completion handler never ran for them, so without this a subscriber saw the print
        start and never end. Same topics and fields as the live path. Never raises.
        """
        if not archive_ids or not self.enabled or not self.connected:
            return
        try:
            from sqlalchemy import select

            from backend.app.core.database import async_session
            from backend.app.models.archive import PrintArchive
            from backend.app.models.print_queue import PrintQueueItem
            from backend.app.services import archive_listing
            from backend.app.services.printer_manager import printer_manager

            async with async_session() as db:
                archives = (
                    await db.execute(
                        select(PrintArchive.id, PrintArchive.filename, PrintArchive.print_name, PrintArchive.status)
                        # A calibration print's run talks to nobody (``archive_listing``).
                        .where(PrintArchive.id.in_(archive_ids), archive_listing.listed_archive_clause())
                        .order_by(PrintArchive.id)
                    )
                ).all()
                jobs = (
                    await db.execute(
                        select(PrintQueueItem.id, PrintQueueItem.archive_id, PrintQueueItem.status).where(
                            PrintQueueItem.archive_id.in_(archive_ids)
                        )
                    )
                ).all()
            info = printer_manager.get_printer(printer_id)
            printer_name = info.name if info else "Unknown"
            for archive_id, filename, print_name, status in archives:
                if status == "printing":
                    continue  # not closed after all
                name = print_name or filename or ""
                if info:
                    await self.on_print_complete(
                        printer_id, info.name, info.serial_number, filename or "", name, status
                    )
                await self.on_archive_updated(archive_id=archive_id, print_name=name, status=status)
                for job_id, job_archive_id, job_status in jobs:
                    if job_archive_id == archive_id and job_status != "printing":
                        await self.on_queue_job_completed(
                            job_id=job_id,
                            filename=name,
                            printer_id=printer_id,
                            printer_name=printer_name,
                            status=job_status,
                        )
        except Exception as e:  # noqa: BLE001 -- the connect path survives a relay failure
            logger.debug("MQTT relay: reconciled prints not published: %s", e)

    # =========================================================================
    # Filament/Spoolman Events
    # =========================================================================

    async def on_filament_low(
        self,
        printer_id: int,
        slot: int | str,
        remaining_percent: int,
        color: str | None = None,
        spool_id: int | None = None,
    ) -> None:
        """Publish ``printers/{serial}/filament/low`` when a loaded spool crosses its low mark.

        Called by the producers of the low-filament notification, once per crossing, whether or not
        any notification provider listens. A printer BamDude holds no record of is not published
        (no serial for the topic). Never raises.
        """
        if not self.enabled or not self.connected:
            return
        try:
            from backend.app.services.printer_manager import printer_manager

            info = printer_manager.get_printer(printer_id)
            if info is None:
                return
            self._publish(
                f"{self.topic_prefix}/printers/{info.serial_number}/filament/low",
                {
                    "printer_id": printer_id,
                    "printer_name": info.name,
                    "printer_serial": info.serial_number,
                    "slot": slot,
                    "remaining_percent": remaining_percent,
                    "color": color,
                    "spool_id": spool_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception as e:  # noqa: BLE001 -- announcing never costs the caller its work
            logger.debug("MQTT relay: filament low not published: %s", e)

    # =========================================================================
    # Smart Plug Events
    # =========================================================================

    async def on_smart_plug_state(
        self,
        plug_id: int,
        plug_name: str,
        state: str,
        printer_id: int | None = None,
        printer_name: str | None = None,
    ):
        """Publish smart plug state change event."""
        if not self.enabled or not self.connected:
            return

        topic = f"{self.topic_prefix}/smart_plugs/on" if state == "on" else f"{self.topic_prefix}/smart_plugs/off"

        self._publish(
            topic,
            {
                "plug_id": plug_id,
                "plug_name": plug_name,
                "state": state,
                "printer_id": printer_id,
                "printer_name": printer_name,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def on_smart_plug_switched(self, plug_id: int, on: bool) -> None:
        """Publish ``smart_plugs/on|off`` for a plug BamDude has just switched. Never raises.

        The one call every place that switches a plug makes after the device accepted the command
        -- the button, the schedule, the automation around a print, the queue waking a printer,
        failure detection (``test_plug_switches_tell_the_relay.py`` fails a switch without it). The
        plug is named by id and read here: two of the callers hold only a stand-in object without a
        name. A Home Assistant script is not a plug and is not published.
        """
        if not self.enabled or not self.connected:
            return
        try:
            from sqlalchemy import select

            from backend.app.core.database import async_session
            from backend.app.models.printer import Printer
            from backend.app.models.smart_plug import SmartPlug

            async with async_session() as db:
                row = (
                    await db.execute(
                        select(
                            SmartPlug.name,
                            SmartPlug.plug_type,
                            SmartPlug.ha_entity_id,
                            SmartPlug.printer_id,
                            Printer.name,
                        )
                        .outerjoin(Printer, Printer.id == SmartPlug.printer_id)
                        .where(SmartPlug.id == plug_id)
                    )
                ).first()
            if row is None:
                return
            plug_name, plug_type, entity_id, printer_id, printer_name = row
            if plug_type == "homeassistant" and (entity_id or "").startswith("script."):
                return
            await self.on_smart_plug_state(
                plug_id=plug_id,
                plug_name=plug_name,
                state="on" if on else "off",
                printer_id=printer_id,
                printer_name=printer_name,
            )
        except Exception as e:  # noqa: BLE001 -- the switch already happened; announcing never undoes it
            logger.debug("MQTT relay: plug %s switch not published: %s", plug_id, e)

    async def on_smart_plug_energy(
        self,
        plug_id: int,
        plug_name: str,
        power: float | None,
        energy_today: float | None,
        energy_total: float | None,
    ):
        """Publish smart plug energy update event. A figure the plug does not report is ``null``."""
        if not self.enabled or not self.connected:
            return

        self._publish(
            f"{self.topic_prefix}/smart_plugs/energy",
            {
                "plug_id": plug_id,
                "plug_name": plug_name,
                "power_watts": power,
                "energy_today_kwh": energy_today,
                "energy_total_kwh": energy_total,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )


# Global instance
mqtt_relay = MQTTRelayService()

# Registers the session hooks that publish ``queue/job_added`` for every committed queue row.
from backend.app.services import queue_job_relay  # noqa: E402, F401
