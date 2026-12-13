"""Home Assistant MQTT discovery for the relay (upstream #3724, N46).

The relay tells Home Assistant how to read the printer status it already
publishes: one retained device config per printer and one per AMS unit, sent
again when Home Assistant or the broker connection comes back, and cleared
when what they describe is gone.
"""

import asyncio
import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.services import mqtt_ha_discovery as ha_discovery
from backend.app.services.bambu_mqtt import PrinterState
from backend.app.services.mqtt_relay import STALE_SCOPES_SETTING, MQTTRelayService, carry_stale_scopes_into

PRINTER_TOPIC = "homeassistant/device/bamdude_SERIAL1/config"
AMS0_TOPIC = "homeassistant/device/bamdude_SERIAL1_ams_0/config"
AMS1_TOPIC = "homeassistant/device/bamdude_SERIAL1_ams_1/config"
STATUS_TOPIC = "bamdude/printers/SERIAL1/status"


def _ams(ams_id: int, trays: int = 4) -> dict:
    return {
        "id": ams_id,
        "humidity": 4,
        "temp": 25.0,
        "tray": [{"id": i, "tray_type": "PLA", "tray_color": "FF0000FF"} for i in range(trays)],
    }


def _state(ams: list | None = None, **kwargs) -> PrinterState:
    raw = {"ams": ams} if ams is not None else {}
    return PrinterState(connected=True, state="RUNNING", raw_data=raw, **kwargs)


@pytest.fixture
def relay():
    service = MQTTRelayService()
    service.enabled = True
    service.connected = True
    service.topic_prefix = "bamdude"
    service.ha_discovery_enabled = True
    service._publish = MagicMock()
    service._publish_clear = MagicMock(return_value=None)
    return service


async def _send(relay, state, name="My P1S", model="P1S"):
    # Each call stands for a later status: the throttle is not what is tested here.
    relay._last_printer_status.clear()
    await relay.on_printer_status(1, state, name, "SERIAL1", printer_model=model)


def _configs(relay) -> dict[str, dict]:
    """Discovery configs published so far, the last one per topic."""
    return {
        call.args[0]: call.args[1]
        for call in relay._publish.call_args_list
        if call.args[0].startswith("homeassistant/")
    }


def _config_topics(relay) -> list[str]:
    return [call.args[0] for call in relay._publish.call_args_list if call.args[0].startswith("homeassistant/")]


def _cleared(relay) -> set[str]:
    return {call.args[0] for call in relay._publish_clear.call_args_list}


class TestPublish:
    async def test_nothing_is_published_while_discovery_is_off(self, relay):
        relay.ha_discovery_enabled = False
        await _send(relay, _state([_ams(0)]))

        assert _config_topics(relay) == []

    async def test_a_printer_and_each_ams_get_their_own_retained_config(self, relay):
        await _send(relay, _state([_ams(0), _ams(1)]))

        assert _config_topics(relay) == [PRINTER_TOPIC, AMS0_TOPIC, AMS1_TOPIC]
        for call in relay._publish.call_args_list:
            assert call.kwargs == {"retain": True}

    async def test_the_config_follows_the_first_status(self, relay):
        await _send(relay, _state([_ams(0)]))

        topics = [call.args[0] for call in relay._publish.call_args_list]
        assert topics.index(STATUS_TOPIC) < topics.index(PRINTER_TOPIC)

    @pytest.mark.parametrize(
        "state",
        [
            PrinterState(connected=False, state="RUNNING"),
            # Connected, but the printer has not reported yet: no AMS layout.
            PrinterState(connected=True),
        ],
    )
    async def test_a_printer_that_has_not_reported_is_not_announced(self, relay, state):
        await _send(relay, state)

        assert _config_topics(relay) == []

    async def test_the_printer_device_names_model_firmware_and_serial(self, relay):
        await _send(relay, _state(firmware_version="01.08.00.00"))

        config = _configs(relay)[PRINTER_TOPIC]
        assert config["device"] == {
            "identifiers": ["bamdude_SERIAL1"],
            "name": "My P1S",
            "manufacturer": "Bambu Lab",
            "serial_number": "SERIAL1",
            "model": "P1S",
            "sw_version": "01.08.00.00",
        }
        assert config["origin"]["name"] == "BamDude"
        assert config["state_topic"] == STATUS_TOPIC

    async def test_an_ams_names_the_printer_as_its_via_device(self, relay):
        await _send(relay, _state([_ams(0)]))

        device = _configs(relay)[AMS0_TOPIC]["device"]
        assert device["via_device"] == "bamdude_SERIAL1"
        assert device["identifiers"] == ["bamdude_SERIAL1_ams_0"]
        assert device["name"] == "My P1S AMS-A"
        assert device["model"] == "AMS"

    async def test_an_ams_has_a_sensor_per_slot(self, relay):
        await _send(relay, _state([_ams(0)]))

        components = _configs(relay)[AMS0_TOPIC]["components"]
        assert {"humidity", "temperature", "slot_1", "slot_2", "slot_3", "slot_4"} <= set(components)
        assert "selectattr('id', 'eq', 0)" in components["slot_1"]["value_template"]

    async def test_every_entity_has_a_unique_id_and_reads_the_status_topic(self, relay):
        await _send(relay, _state([_ams(0)]))

        unique_ids = []
        for config in _configs(relay).values():
            for component in config["components"].values():
                if component["platform"] == "device_automation":
                    continue
                unique_ids.append(component["unique_id"])
                # Only the events have a topic of their own.
                if component["platform"] != "event":
                    assert "state_topic" not in component
        assert len(unique_ids) == len(set(unique_ids))

    async def test_availability_needs_bamdude_and_the_printer(self, relay):
        await _send(relay, _state())

        config = _configs(relay)[PRINTER_TOPIC]
        assert config["availability_mode"] == "all"
        assert [entry["topic"] for entry in config["availability"]] == ["bamdude/status", STATUS_TOPIC]
        # The connectivity sensor has to stay readable while the printer is offline.
        online = config["components"]["online"]
        assert [entry["topic"] for entry in online["availability"]] == ["bamdude/status"]

    async def test_events_use_the_existing_topics(self, relay):
        await _send(relay, _state())

        components = _configs(relay)[PRINTER_TOPIC]["components"]
        triggers = {c["type"]: c["topic"] for c in components.values() if c["platform"] == "device_automation"}
        assert triggers == {
            "print_started": "bamdude/printers/SERIAL1/print/started",
            "print_completed": "bamdude/printers/SERIAL1/print/completed",
            "print_failed": "bamdude/printers/SERIAL1/print/failed",
            "error": "bamdude/printers/SERIAL1/error",
            "filament_low": "bamdude/printers/SERIAL1/filament/low",
        }
        print_event = components["print_event"]
        assert print_event["state_topic"] == "bamdude/printers/SERIAL1/print/+"
        assert print_event["event_types"] == ["started", "completed", "failed"]
        assert "event_type" in print_event["value_template"]

    async def test_nothing_can_be_commanded(self, relay):
        await _send(relay, _state([_ams(0)]))

        assert "command_topic" not in json.dumps(_configs(relay))

    @pytest.mark.parametrize(
        ("model", "chamber", "door"),
        [
            ("P1S", False, False),
            ("X1C", True, True),
            ("A1 Mini", False, False),
            # Ours: the door only where BamDude reads one (utils/printer_models.has_door_sensor) – the
            # printer card shows no door on an H2D either, and a door that never opens is no entity.
            ("H2D", True, False),
            ("X2D", True, True),
            # The chamber follows supports_chamber_temp, the REST status's own filter; ours has no
            # H3C / P3C yet (upstream #3737, audit N34).
            ("H3C", False, False),
        ],
    )
    async def test_chamber_and_door_only_on_models_that_have_them(self, relay, model, chamber, door):
        await _send(relay, _state(), model=model)

        components = _configs(relay)[PRINTER_TOPIC]["components"]
        assert ("chamber_temperature" in components) is chamber
        assert ("door" in components) is door

    async def test_a_second_nozzle_gets_its_own_temperature(self, relay):
        await _send(relay, _state(temperatures={"nozzle": 220.0, "nozzle_2": 210.0}), model="H2D")

        assert "nozzle_2_temperature" in _configs(relay)[PRINTER_TOPIC]["components"]

    async def test_the_status_carries_what_the_device_is_built_from(self, relay):
        await _send(relay, _state(firmware_version="01.08.00.00"))

        payload = next(c.args[1] for c in relay._publish.call_args_list if c.args[0] == STATUS_TOPIC)
        assert payload["model"] == "P1S"
        assert payload["firmware_version"] == "01.08.00.00"
        assert "stg_cur_name" in payload


class TestResend:
    async def test_an_unchanged_printer_is_announced_once(self, relay):
        await _send(relay, _state([_ams(0)]))
        await _send(relay, _state([_ams(0)], progress=50))

        assert _config_topics(relay) == [PRINTER_TOPIC, AMS0_TOPIC]

    async def test_a_rename_is_published_for_the_printer_and_its_ams(self, relay):
        await _send(relay, _state([_ams(0)]))
        relay._publish.reset_mock()

        await _send(relay, _state([_ams(0)]), name="Workshop")

        configs = _configs(relay)
        assert configs[PRINTER_TOPIC]["device"]["name"] == "Workshop"
        assert configs[AMS0_TOPIC]["device"]["name"] == "Workshop AMS-A"

    async def test_an_added_ams_is_published_without_touching_the_rest(self, relay):
        await _send(relay, _state([_ams(0)]))
        relay._publish.reset_mock()

        await _send(relay, _state([_ams(0), _ams(1)]))

        assert _config_topics(relay) == [AMS1_TOPIC]
        assert _cleared(relay) == set()

    async def test_home_assistant_coming_online_gets_every_config_again(self, relay):
        await _send(relay, _state([_ams(0)]))
        sent = _configs(relay)
        relay._publish.reset_mock()

        relay._on_message(None, None, SimpleNamespace(topic="homeassistant/status", payload=b"online"))

        assert _configs(relay) == sent
        for call in relay._publish.call_args_list:
            assert call.kwargs == {"retain": True}

    async def test_home_assistant_going_offline_sends_nothing(self, relay):
        await _send(relay, _state())
        relay._publish.reset_mock()

        relay._on_message(None, None, SimpleNamespace(topic="homeassistant/status", payload=b"offline"))

        relay._publish.assert_not_called()

    async def test_a_reconnect_subscribes_and_sends_every_config_again(self, relay):
        await _send(relay, _state([_ams(0)]))
        sent = _configs(relay)
        relay._publish.reset_mock()
        client = MagicMock()

        relay._on_connect(client, None, {}, 0)

        subscribed = [topic for topic, _qos in client.subscribe.call_args.args[0]]
        assert subscribed == ["homeassistant/device/+/config", "homeassistant/status"]
        assert _configs(relay) == sent

    async def test_a_connect_without_discovery_subscribes_to_nothing_of_home_assistants(self, relay):
        """An installation that never turned discovery on neither reads nor
        clears other integrations' configs, and meets no broker ACL for them."""
        relay.ha_discovery_enabled = False
        client = MagicMock()
        relay.client = client

        with patch("backend.app.services.mqtt_relay.threading.Timer") as timer:
            relay._on_connect(client, None, {}, 0)

        client.subscribe.assert_not_called()
        timer.assert_not_called()

    async def test_a_prefix_given_up_is_swept_for_a_while_then_released(self, relay):
        """Configs left from before discovery was turned off are cleared, then
        the relay stops receiving other integrations' configs and forgets the pair."""
        relay.ha_discovery_enabled = False
        relay._stale_scopes.add(("homeassistant", "bamdude"))
        relay._loop = asyncio.get_running_loop()
        relay._save_stale_scopes = AsyncMock()
        client = MagicMock()
        relay.client = client

        with patch("backend.app.services.mqtt_relay.threading.Timer") as timer:
            relay._on_connect(client, None, {}, 0)

        subscribed = [topic for topic, _qos in client.subscribe.call_args.args[0]]
        assert subscribed == ["homeassistant/device/+/config"]
        delay, end_sweep = timer.call_args.args
        assert delay == relay.SWEEP_SECONDS
        end_sweep(*timer.call_args.kwargs["args"])
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        client.unsubscribe.assert_called_once_with(["homeassistant/device/+/config"])
        assert relay._stale_scopes == set()
        relay._save_stale_scopes.assert_awaited_once()

    @pytest.mark.parametrize("interruption", ["disconnected", "reconnected"])
    async def test_a_sweep_cut_short_keeps_its_prefixes(self, relay, interruption):
        """A retained config may not have arrived yet: the next connect sweeps again."""
        relay.ha_discovery_enabled = False
        relay._stale_scopes.add(("homeassistant", "bamdude"))
        relay._loop = asyncio.get_running_loop()
        relay._save_stale_scopes = AsyncMock()
        client = MagicMock()
        relay.client = client

        with patch("backend.app.services.mqtt_relay.threading.Timer") as timer:
            relay._on_connect(client, None, {}, 0)
        if interruption == "disconnected":
            relay.connected = False
        else:
            relay._connects += 1
        timer.call_args.args[1](*timer.call_args.kwargs["args"])
        await asyncio.sleep(0)

        assert relay._stale_scopes == {("homeassistant", "bamdude")}
        relay._save_stale_scopes.assert_not_called()

    async def test_an_earlier_sweep_leaves_a_later_connections_subscription_alone(self, relay):
        """Paho reconnected the same client within the sweep: the later sweep's retained
        configs may still be on the way, and it ends its own subscription."""
        relay.ha_discovery_enabled = False
        relay._stale_scopes.add(("homeassistant", "bamdude"))
        relay._loop = asyncio.get_running_loop()
        relay._save_stale_scopes = AsyncMock()
        client = MagicMock()
        relay.client = client

        with patch("backend.app.services.mqtt_relay.threading.Timer") as timer:
            relay._on_connect(client, None, {}, 0)
            relay._on_connect(client, None, {}, 0)
        earlier, later = timer.call_args_list

        earlier.args[1](*earlier.kwargs["args"])
        client.unsubscribe.assert_not_called()
        assert relay._stale_scopes == {("homeassistant", "bamdude")}

        later.args[1](*later.kwargs["args"])
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        client.unsubscribe.assert_called_once_with(["homeassistant/device/+/config"])
        assert relay._stale_scopes == set()

    async def test_a_sweep_keeps_the_active_subscription_and_releases_the_old_pair(self, relay):
        """Discovery on, an old prefix swept: the active subscription stays."""
        relay._stale_scopes.add(("ha", "bamdude"))
        relay._loop = asyncio.get_running_loop()
        relay._save_stale_scopes = AsyncMock()
        client = MagicMock()
        relay.client = client

        with patch("backend.app.services.mqtt_relay.threading.Timer") as timer:
            relay._on_connect(client, None, {}, 0)
        timer.call_args.args[1](*timer.call_args.kwargs["args"])

        client.unsubscribe.assert_called_once_with(["ha/device/+/config"])
        assert relay._stale_scopes == set()

    async def test_the_birth_message_is_ignored_with_discovery_off(self, relay):
        await _send(relay, _state())
        relay.ha_discovery_enabled = False
        relay._publish.reset_mock()

        relay._on_message(None, None, SimpleNamespace(topic="homeassistant/status", payload=b"online"))

        relay._publish.assert_not_called()

    async def test_a_custom_discovery_prefix_is_used_throughout(self, relay):
        relay.ha_discovery_prefix = "ha"
        await _send(relay, _state([_ams(0)]))

        assert [call.args[0] for call in relay._publish.call_args_list if "/device/" in call.args[0]] == [
            "ha/device/bamdude_SERIAL1/config",
            "ha/device/bamdude_SERIAL1_ams_0/config",
        ]


class TestClear:
    async def test_a_removed_ams_is_cleared(self, relay):
        await _send(relay, _state([_ams(0), _ams(1)]))
        relay._publish.reset_mock()

        await _send(relay, _state([_ams(0)]))

        assert _cleared(relay) == {AMS1_TOPIC}
        assert _config_topics(relay) == []

    async def test_a_cleared_ams_is_not_sent_again_on_a_reconnect(self, relay):
        await _send(relay, _state([_ams(0), _ams(1)]))
        await _send(relay, _state([_ams(0)]))
        relay._publish.reset_mock()

        relay._on_connect(MagicMock(), None, {}, 0)

        assert AMS1_TOPIC not in _config_topics(relay)

    async def test_a_deleted_printer_is_cleared_with_its_ams(self, relay):
        await _send(relay, _state([_ams(0)]))

        await relay.clear_forgotten(relay.forget_printer("SERIAL1"))

        assert _cleared(relay) == {PRINTER_TOPIC, AMS0_TOPIC}
        assert relay._discovery_sent == {}

    async def test_deleting_one_printer_leaves_the_other(self, relay):
        await _send(relay, _state([_ams(0)]))
        relay._last_printer_status.clear()
        await relay.on_printer_status(2, _state(), "Other", "SERIAL10", printer_model="A1")

        await relay.clear_forgotten(relay.forget_printer("SERIAL1"))

        assert _cleared(relay) == {PRINTER_TOPIC, AMS0_TOPIC}
        assert list(relay._discovery_sent) == ["homeassistant/device/bamdude_SERIAL10/config"]

    async def test_a_printer_deleted_before_it_reported_is_still_cleared(self, relay):
        # Its config is on the broker from before a restart.
        await relay.clear_forgotten(relay.forget_printer("SERIAL1"))

        assert _cleared(relay) == {PRINTER_TOPIC}

    async def test_deleting_a_printer_clears_nothing_while_discovery_is_off(self, relay):
        relay.ha_discovery_enabled = False

        await relay.clear_forgotten(relay.forget_printer("SERIAL1"))

        relay._publish_clear.assert_not_called()

    async def test_a_config_left_on_the_broker_is_cleared_too(self, relay):
        """After a restart nothing has been published yet, but the broker still
        holds the retained configs: they come back over the subscription."""
        config = {"state_topic": STATUS_TOPIC}
        relay._on_message(None, None, SimpleNamespace(topic=AMS1_TOPIC, payload=json.dumps(config).encode()))

        await _send(relay, _state([_ams(0)]))

        assert _cleared(relay) == {AMS1_TOPIC}

    async def test_a_config_that_arrives_after_the_printer_reported_is_cleared_too(self, relay):
        """The broker answers the subscription when it gets to it."""
        await _send(relay, _state([_ams(0)]))
        config = {"state_topic": STATUS_TOPIC}
        relay._on_message(None, None, SimpleNamespace(topic=AMS1_TOPIC, payload=json.dumps(config).encode()))
        relay._publish.reset_mock()

        await _send(relay, _state([_ams(0)]))

        assert _cleared(relay) == {AMS1_TOPIC}
        assert _config_topics(relay) == []

    async def test_our_own_config_coming_back_changes_nothing(self, relay):
        await _send(relay, _state([_ams(0)]))
        config = json.dumps(relay._discovery_sent[AMS0_TOPIC]).encode()
        relay._on_message(None, None, SimpleNamespace(topic=AMS0_TOPIC, payload=config))
        relay._publish.reset_mock()

        await _send(relay, _state([_ams(0)]))

        assert _config_topics(relay) == []
        relay._publish_clear.assert_not_called()

    async def test_another_instances_config_is_left_alone(self, relay):
        config = {"state_topic": "other/printers/SERIAL9/status"}
        topic = "homeassistant/device/bamdude_SERIAL9/config"
        relay._on_message(None, None, SimpleNamespace(topic=topic, payload=json.dumps(config).encode()))
        relay._on_message(
            None, None, SimpleNamespace(topic="homeassistant/device/zigbee_1/config", payload=json.dumps(config))
        )

        await relay._clear_discovery()

        relay._publish_clear.assert_not_called()


def _retained(relay, topic: str, state_topic: str = STATUS_TOPIC):
    """A retained discovery config arriving over the subscription."""
    payload = json.dumps({"state_topic": state_topic}).encode()
    relay._on_message(None, None, SimpleNamespace(topic=topic, payload=payload))


class TestBrokerOutage:
    """What changed while the broker was unreachable is cleared once it is back."""

    async def test_a_printer_deleted_offline_is_not_announced_again(self, relay):
        await _send(relay, _state([_ams(0)]))
        relay.connected = False
        relay._publish_clear.return_value = None

        await relay.clear_forgotten(relay.forget_printer("SERIAL1"))
        relay.connected = True
        relay._publish.reset_mock()
        relay._on_connect(MagicMock(), None, {}, 0)

        assert _config_topics(relay) == []

    async def test_a_config_whose_printer_is_gone_is_cleared(self, relay):
        relay._loop = MagicMock()
        relay._loop.is_closed.return_value = False
        with patch("backend.app.services.mqtt_relay.asyncio.run_coroutine_threadsafe") as run:
            _retained(relay, PRINTER_TOPIC)
        coroutine = run.call_args.args[0]

        with patch.object(relay, "_printer_exists", AsyncMock(return_value=False)):
            await coroutine

        assert _cleared(relay) == {PRINTER_TOPIC}

    async def test_a_config_whose_printer_exists_is_kept(self, relay):
        with patch.object(relay, "_printer_exists", AsyncMock(return_value=True)):
            await relay._clear_if_orphaned(PRINTER_TOPIC, "SERIAL1")

        relay._publish_clear.assert_not_called()

    async def test_a_failed_lookup_keeps_the_config(self, relay):
        with patch.object(relay, "_printer_exists", AsyncMock(return_value=None)):
            await relay._clear_if_orphaned(PRINTER_TOPIC, "SERIAL1")

        relay._publish_clear.assert_not_called()

    async def test_the_printer_is_looked_up_in_the_database(self, relay, db_session):
        from backend.app.models.printer import Printer

        db_session.add(Printer(name="P", serial_number="SERIAL1", ip_address="10.0.0.1", access_code="12345678"))
        await db_session.commit()

        # A session of its own, as the relay opens one: closing it must not close the fixture's.
        sessions = async_sessionmaker(db_session.bind, expire_on_commit=False)
        with patch("backend.app.core.database.async_session", sessions):
            assert await relay._printer_exists("SERIAL1") is True
            assert await relay._printer_exists("SERIAL2") is False
            # Ours: the serial comes from a config of ours, as the record held it; an edited serial
            # no longer owns the old config.
            assert await relay._printer_exists("serial1") is False
        assert db_session.is_active

    async def test_our_own_configs_are_not_looked_up(self, relay):
        await _send(relay, _state())
        relay._loop = MagicMock()
        relay._loop.is_closed.return_value = False

        with patch("backend.app.services.mqtt_relay.asyncio.run_coroutine_threadsafe") as run:
            _retained(relay, PRINTER_TOPIC)

        run.assert_not_called()

    async def test_a_config_left_after_turning_discovery_off_is_cleared(self, relay):
        """Turned off while the broker was down, or before a restart: the pair was kept to sweep."""
        relay.ha_discovery_enabled = False
        relay._stale_scopes.add(("homeassistant", "bamdude"))

        _retained(relay, PRINTER_TOPIC)

        assert _cleared(relay) == {PRINTER_TOPIC}

    async def test_a_config_under_our_prefixes_is_left_alone_when_discovery_was_never_given_up(self, relay):
        """Another BamDude on the broker with the same topic prefix keeps its devices."""
        relay.ha_discovery_enabled = False

        _retained(relay, PRINTER_TOPIC)

        relay._publish_clear.assert_not_called()

    async def test_another_instances_config_is_left_alone_with_discovery_off(self, relay):
        relay.ha_discovery_enabled = False

        _retained(relay, "homeassistant/device/bamdude_SERIAL9/config", "other/printers/SERIAL9/status")

        relay._publish_clear.assert_not_called()

    async def test_configs_under_an_old_prefix_are_swept_on_the_next_connect(self, relay):
        relay._stale_scopes.add(("ha", "bamdude"))
        client = MagicMock()
        relay.client = client

        with patch("backend.app.services.mqtt_relay.threading.Timer"):
            relay._on_connect(client, None, {}, 0)
        _retained(relay, "ha/device/bamdude_SERIAL1/config")

        subscribed = [topic for topic, _qos in client.subscribe.call_args.args[0]]
        assert "ha/device/+/config" in subscribed
        assert _cleared(relay) == {"ha/device/bamdude_SERIAL1/config"}

    async def test_configs_under_the_current_prefixes_are_not_swept(self, relay):
        await _send(relay, _state())

        _retained(relay, PRINTER_TOPIC)

        relay._publish_clear.assert_not_called()


def _settings(**overrides) -> dict:
    return {
        "mqtt_enabled": True,
        "mqtt_broker": "broker.local",
        "mqtt_topic_prefix": "bamdude",
        "mqtt_ha_discovery_enabled": True,
        "mqtt_ha_discovery_prefix": "homeassistant",
        **overrides,
    }


class TestConfigure:
    @pytest.fixture
    def configured(self, relay):
        """A relay that has announced a printer, and whose reconfigure does not
        touch a broker."""
        relay.client = None
        relay._connect = AsyncMock(return_value=True)
        relay._configure_smart_plug_service = AsyncMock()
        yield relay

    async def test_saving_unchanged_settings_clears_nothing(self, configured):
        await _send(configured, _state([_ams(0)]))

        await configured.configure(_settings())

        configured._publish_clear.assert_not_called()
        assert set(configured._discovery_sent) == {PRINTER_TOPIC, AMS0_TOPIC}

    @pytest.mark.parametrize(
        "change",
        [
            {"mqtt_ha_discovery_enabled": False},
            {"mqtt_ha_discovery_prefix": "ha"},
            {"mqtt_topic_prefix": "printers"},
            {"mqtt_enabled": False},
        ],
        ids=["toggle off", "discovery prefix", "topic prefix", "relay off"],
    )
    async def test_the_old_configs_are_cleared(self, configured, change):
        await _send(configured, _state([_ams(0)]))

        await configured.configure(_settings(**change))

        assert _cleared(configured) == {PRINTER_TOPIC, AMS0_TOPIC}
        assert configured._discovery_sent == {}

    async def test_the_printer_is_announced_under_the_new_prefix(self, configured):
        await _send(configured, _state())
        await configured.configure(_settings(mqtt_ha_discovery_prefix="ha"))
        configured._publish.reset_mock()

        await _send(configured, _state())

        assert _config_topics(configured) == []
        assert [c.args[0] for c in configured._publish.call_args_list if c.args[0].startswith("ha/")] == [
            "ha/device/bamdude_SERIAL1/config"
        ]

    async def test_a_prefix_change_with_the_broker_down_is_swept_later(self, configured):
        await _send(configured, _state())
        configured.connected = False

        await configured.configure(_settings(mqtt_ha_discovery_prefix="ha"))

        assert ("homeassistant", "bamdude") in configured._stale_scopes

    async def test_old_prefixes_survive_a_restart(self, configured, db_session):
        """Changed while the broker was down, and BamDude restarted before it came back."""
        sessions = async_sessionmaker(db_session.bind, expire_on_commit=False)
        with patch("backend.app.core.database.async_session", sessions):
            await _send(configured, _state())
            configured.connected = False
            await configured.configure(_settings(mqtt_ha_discovery_prefix="ha"))

            restarted = MQTTRelayService()
            assert await restarted._load_stale_scopes() == {("homeassistant", "bamdude")}

            # Back to the old prefixes: they are kept, and the prefix left now is swept instead.
            await configured.configure(_settings())
            assert await MQTTRelayService()._load_stale_scopes() == {("ha", "bamdude")}

    async def test_going_back_to_old_prefixes_keeps_their_configs(self, configured):
        configured._stale_scopes.add(("homeassistant", "bamdude"))

        await configured.configure(_settings())

        assert configured._stale_scopes == set()

    async def test_the_ams_is_cleared_before_its_printer(self, configured):
        await _send(configured, _state([_ams(0)]))

        await configured.configure(_settings(mqtt_ha_discovery_enabled=False))

        assert [call.args[0] for call in configured._publish_clear.call_args_list] == [AMS0_TOPIC, PRINTER_TOPIC]

    async def test_equal_prefixes_turn_discovery_off(self, configured):
        configured.ha_discovery_enabled = False

        await configured.configure(_settings(mqtt_topic_prefix="homeassistant/"))

        assert configured.ha_discovery_enabled is False

    async def test_unchanged_settings_keep_the_connection(self, configured):
        """A restore or a reset that wrote the same values: no offline flap in Home Assistant."""
        await configured.configure(_settings())
        configured.client = MagicMock()
        configured.disconnect = AsyncMock()
        configured._connect.reset_mock()
        configured._configure_smart_plug_service.reset_mock()

        assert await configured.configure(_settings()) is True

        configured.disconnect.assert_not_called()
        configured._connect.assert_not_called()
        configured._configure_smart_plug_service.assert_not_called()

    async def test_the_external_url_is_taken_without_reconnecting(self, configured):
        await configured.configure(_settings(external_url="http://old.local"))
        configured.client = MagicMock()
        configured.disconnect = AsyncMock()
        configured._connect.reset_mock()

        await configured.configure(_settings(external_url=" http://farm.local:8000 "))

        configured._connect.assert_not_called()
        assert configured._external_url == "http://farm.local:8000"

    @pytest.mark.parametrize(
        ("change", "connected"),
        [({"mqtt_broker": "other.local"}, True), ({}, False)],
        ids=["changed broker", "connection lost"],
    )
    async def test_a_changed_connection_or_a_lost_one_reconnects(self, configured, change, connected):
        await configured.configure(_settings())
        configured.client = MagicMock()
        configured.connected = connected
        configured.disconnect = AsyncMock()
        configured._connect.reset_mock()

        await configured.configure(_settings(**change))

        configured.disconnect.assert_awaited_once()
        configured._connect.assert_awaited_once()

    async def test_a_blank_discovery_prefix_falls_back_to_the_default(self, configured):
        await configured.configure(_settings(mqtt_ha_discovery_prefix="  "))

        assert configured.ha_discovery_prefix == "homeassistant"
        assert configured.ha_discovery_enabled is True


class TestDeletion:
    """The delete route forgets at once and clears last (r2): a request cut short in between
    never has the printer announced again."""

    async def test_a_deleted_printer_is_forgotten_before_it_is_cleared(self, relay):
        await _send(relay, _state([_ams(0)]))
        relay._publish.reset_mock()

        topics = relay.forget_printer("SERIAL1")
        relay._resend_discovery()

        relay._publish.assert_not_called()
        relay._publish_clear.assert_not_called()
        assert topics == [AMS0_TOPIC, PRINTER_TOPIC]

        await relay.clear_forgotten(topics)

        assert [call.args[0] for call in relay._publish_clear.call_args_list] == [AMS0_TOPIC, PRINTER_TOPIC]

    async def test_a_forgotten_config_left_on_the_broker_is_cleared_on_the_next_connection(self, relay):
        """The request was cut short before the clear: the orphan check is not skipped."""
        await _send(relay, _state())
        relay.forget_printer("SERIAL1")
        relay._loop = asyncio.get_running_loop()
        relay._printer_exists = AsyncMock(return_value=False)

        _retained(relay, PRINTER_TOPIC)
        for _ in range(5):
            await asyncio.sleep(0)

        assert _cleared(relay) == {PRINTER_TOPIC}

    async def test_a_printer_added_back_before_the_clear_keeps_its_config(self, relay):
        await _send(relay, _state())
        topics = relay.forget_printer("SERIAL1")
        await _send(relay, _state())

        await relay.clear_forgotten(topics)

        relay._publish_clear.assert_not_called()
        assert PRINTER_TOPIC in relay._discovery_sent

    async def test_nothing_is_forgotten_while_discovery_is_off(self, relay):
        await _send(relay, _state())
        relay.ha_discovery_enabled = False

        assert relay.forget_printer("SERIAL1") == []
        assert PRINTER_TOPIC in relay._discovery_sent


class TestFullRestore:
    """A full restore keeps the pairs still to sweep, and the pair in use (r2): they are
    this broker's state, and a backup from before discovery has none."""

    def _copy(self, tmp_path, rows: dict[str, str]):
        import sqlite3

        path = tmp_path / "bamdude.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", list(rows.items()))
        conn.commit()
        conn.close()
        return path

    def _row(self, path):
        import sqlite3

        conn = sqlite3.connect(path)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (STALE_SCOPES_SETTING,)).fetchone()
        finally:
            conn.close()
        return None if row is None else json.loads(row[0])

    async def test_the_pair_in_use_and_those_still_to_sweep_are_carried(self, relay):
        relay.ha_discovery_prefix = "homeassistant"
        relay._stale_scopes.add(("ha", "bamdude"))
        relay._load_stale_scopes = AsyncMock(return_value={("old", "farm")})

        assert await relay.scopes_to_carry() == {("homeassistant", "bamdude"), ("ha", "bamdude"), ("old", "farm")}

    async def test_with_discovery_off_only_the_pairs_still_to_sweep_are_carried(self, relay):
        relay.ha_discovery_enabled = False
        relay._load_stale_scopes = AsyncMock(return_value=set())

        assert await relay.scopes_to_carry() == set()

    def test_a_backup_without_the_row_gets_one(self, tmp_path):
        path = self._copy(tmp_path, {"mqtt_ha_discovery_enabled": "false"})

        carry_stale_scopes_into(path, {("homeassistant", "bamdude")})

        assert self._row(path) == [["homeassistant", "bamdude"]]

    @pytest.mark.parametrize(
        ("stored", "expected"),
        [
            ('[["ha", "bamdude"]]', [["ha", "bamdude"], ["homeassistant", "bamdude"]]),
            ("not json", [["homeassistant", "bamdude"]]),
            ('{"ha": 1}', [["homeassistant", "bamdude"]]),
        ],
        ids=["joined", "unreadable", "not a list"],
    )
    def test_the_backups_row_is_joined_or_replaced(self, tmp_path, stored, expected):
        path = self._copy(tmp_path, {STALE_SCOPES_SETTING: stored})

        carry_stale_scopes_into(path, {("homeassistant", "bamdude")})

        assert self._row(path) == expected

    def test_nothing_to_carry_leaves_the_copy_alone(self, tmp_path):
        path = self._copy(tmp_path, {})

        carry_stale_scopes_into(path, set())

        assert self._row(path) is None

    async def test_a_restored_discovery_on_the_same_pair_keeps_its_devices(self):
        """After the restart: the carried pair in use is dropped by the first configure."""
        restarted = MQTTRelayService()
        restarted._load_stale_scopes = AsyncMock(return_value={("homeassistant", "bamdude")})
        restarted._save_stale_scopes = AsyncMock()
        restarted._connect = AsyncMock(return_value=True)
        restarted._configure_smart_plug_service = AsyncMock()

        await restarted.configure(_settings())

        assert restarted._stale_scopes == set()

    def test_the_zip_restore_carries_them(self):
        from backend.app.api.routes import settings as settings_routes

        assert "carry_stale_scopes_into" in inspect.getsource(settings_routes._restore_backup)

    def test_the_zip_restore_holds_the_row_until_the_restart_unless_it_failed(self):
        from backend.app.api.routes import settings as settings_routes

        source = inspect.getsource(settings_routes._restore_backup)
        assert source.index("hold_stale_scopes_row(True)") < source.index("close_all_connections()")
        released = source.index("hold_stale_scopes_row(False)")
        assert source.rindex("if not files.committed:", 0, released) > source.index("hold_stale_scopes_row(True)")
        # Before the finish, which may raise.
        assert released < source.index("await _file_work(files.finish)")

    async def test_a_held_row_is_not_written_over_the_carried_pairs(self, relay, db_session):
        """A sweep that ends after the restore, before the restart, keeps to memory."""
        sessions = async_sessionmaker(db_session.bind, expire_on_commit=False)
        with patch("backend.app.core.database.async_session", sessions):
            relay._stale_scopes.add(("old", "bamdude"))
            await relay._save_stale_scopes()
            relay.hold_stale_scopes_row(True)
            relay._stale_scopes.clear()

            await relay._save_stale_scopes()
            assert await MQTTRelayService()._load_stale_scopes() == {("old", "bamdude")}

            relay.hold_stale_scopes_row(False)
            await relay._save_stale_scopes()
            assert await MQTTRelayService()._load_stale_scopes() == set()


class TestExternalUrl:
    async def test_a_new_link_is_published_with_the_next_status(self, relay):
        await _send(relay, _state())
        relay._publish.reset_mock()

        relay.set_external_url("http://farm.local:8000")
        await _send(relay, _state())

        assert _configs(relay)[PRINTER_TOPIC]["device"]["configuration_url"] == "http://farm.local:8000"


class TestTopics:
    def test_only_our_discovery_topics_are_recognised(self):
        assert ha_discovery.device_id_from_topic("homeassistant", PRINTER_TOPIC) == "bamdude_SERIAL1"
        assert ha_discovery.device_id_from_topic("homeassistant", "homeassistant/device/zigbee_1/config") is None
        assert ha_discovery.device_id_from_topic("homeassistant", "homeassistant/status") is None
        assert ha_discovery.device_id_from_topic("ha", PRINTER_TOPIC) is None

    def test_a_printer_does_not_own_another_whose_serial_starts_the_same(self):
        assert ha_discovery.belongs_to_printer("bamdude_SERIAL1_ams_0", "SERIAL1")
        assert not ha_discovery.belongs_to_printer("bamdude_SERIAL10", "SERIAL1")
        assert not ha_discovery.belongs_to_printer("bamdude_SERIAL10_ams_0", "SERIAL1")

    # Ours: a unit's type is utils/tray_ids's – its info-derived ``ams_type``, else its id; the
    # firmware's module name is not read.
    @pytest.mark.parametrize(
        ("unit", "model"),
        [
            ({"id": 0, "ams_type": 1}, "AMS"),
            ({"id": 0, "ams_type": 2}, "AMS Lite"),
            ({"id": 6, "ams_type": 5}, "AMS Lite"),
            ({"id": 0, "ams_type": 3}, "AMS 2 Pro"),
            ({"id": 128, "is_ams_ht": True}, "AMS HT"),
            ({"id": 128}, "AMS HT"),
            ({"id": 32, "ams_type": 6}, "AMS 3H"),
            ({"id": 32}, "AMS 3H"),
            ({"id": 33, "ams_type": 7}, "AMS 3P"),
            ({"id": 0}, "AMS"),
            ({"id": 0, "ams_type": 99}, "AMS"),
            ({"id": 0, "module_type": "ams_f1"}, "AMS"),
        ],
    )
    def test_the_ams_model(self, unit, model):
        assert ha_discovery.ams_model(unit) == model

    def test_an_ams_lite_has_no_humidity_or_temperature(self):
        config = ha_discovery.build_ams_config(
            topic_prefix="bamdude",
            serial="S",
            printer_name="A1",
            unit={"id": 0, "ams_type": 2, "tray": [{"id": 0}]},
        )

        assert set(config["components"]) == {"slot_1"}
        assert config["device"]["model"] == "AMS Lite"

    def test_an_ams_with_nothing_to_show_is_not_announced(self):
        snapshot = {
            "ams": [
                {"id": 0, "ams_type": 2, "tray": []},
                {"id": 1, "ams_type": 2, "tray": [{"id": 0}]},
            ]
        }

        configs = ha_discovery.build_configs(
            discovery_prefix="homeassistant",
            topic_prefix="bamdude",
            serial="S",
            name="A1",
            model="A1",
            snapshot=snapshot,
            temperatures={},
        )

        assert set(configs) == {
            "homeassistant/device/bamdude_S/config",
            "homeassistant/device/bamdude_S_ams_1/config",
        }

    @pytest.mark.parametrize("unit", [{"id": 0, "ams_type": 3}, {"id": 128}])
    def test_only_units_with_a_dryer_count_drying_down(self, unit):
        config = ha_discovery.build_ams_config(topic_prefix="b", serial="S", printer_name="P", unit=unit)

        assert "drying_time" in config["components"]

    def test_a_plain_ams_counts_no_drying_down(self):
        config = ha_discovery.build_ams_config(topic_prefix="b", serial="S", printer_name="P", unit={"id": 0})

        assert "drying_time" not in config["components"]

    @pytest.mark.parametrize(
        ("unit", "name"),
        [
            ({"id": 0}, "AMS-A"),
            ({"id": 1}, "AMS-B"),
            ({"id": 128, "is_ams_ht": True}, "HT-A"),
            ({"id": 32, "ams_type": 6}, "AMS-3H"),
            ({"id": 33, "ams_type": 7}, "AMS-3P"),
        ],
    )
    def test_a_unit_is_named_as_bamdude_names_it(self, unit, name):
        """Ours: the short name the rest of BamDude shows (utils/tray_ids.unit_name)."""
        assert ha_discovery.ams_unit_name(unit) == name


async def test_the_prefixes_still_to_sweep_stay_out_of_a_git_backup(db_session):
    """Ours: a fact about this installation's own broker – the Git backup leaves it out."""
    from backend.app.models.settings import Settings
    from backend.app.services.git_backup import GitBackupService
    from backend.app.services.mqtt_relay import STALE_SCOPES_SETTING

    db_session.add(Settings(key=STALE_SCOPES_SETTING, value='[["homeassistant", "bamdude"]]'))
    db_session.add(Settings(key="mqtt_ha_discovery_enabled", value="true"))
    await db_session.commit()
    files: dict = {}

    await GitBackupService()._collect_settings(db_session, files)

    exported = files["settings/app_settings.json"]["settings"]
    assert STALE_SCOPES_SETTING not in exported
    assert exported["mqtt_ha_discovery_enabled"] == "true"
