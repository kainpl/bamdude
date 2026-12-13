"""BIQU Panda Breath over MQTT (upstream Bambuddy #1466).

The payloads are the shape firmware 1.0.4 declares in its Home Assistant
discovery messages: one JSON state document per device, "ON"/"OFF" switches,
the three working modes as text, and the bound printer's serial number.

Ours differs from upstream where our rules do: the broker's TLS follows
``mqtt_tls_verify`` (``configure_broker_tls``), a client is retired through
``retire_paho_client`` and a command is published off the event loop.
"""

import json
import logging
import math
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.services.panda_breath import PandaBreathService
from backend.tests.bounds import EVENTUALLY

STATE = {
    "chamber_temp": 41.5,
    "target_temp": 50,
    "work_on": "ON",
    "mode": "auto mode",
    "filament_drying_mode": "pla",
    "drying_running": "OFF",
    "drying_remaining_min": 0,
    "printer_sn": "01P00A123456789",
    "printer_bind": "bind",
    "filter_temp": 30,
}

ON = {"mqtt_enabled": True, "panda_breath_enabled": True, "mqtt_broker": "broker", "mqtt_port": 1884}


def _service() -> PandaBreathService:
    service = PandaBreathService()
    service.enabled = True
    service.connected = True
    return service


@pytest.fixture
def printers():
    """printer_manager knows printer 7 by its serial number, printer 8 by another."""
    serials = {7: "01P00A123456789", 8: "01P00A999999999"}
    pm = MagicMock()
    pm.printer_id_for_serial.side_effect = lambda s: next(
        (pid for pid, sn in serials.items() if sn.upper() == (s or "").strip().upper()), None
    )
    pm.get_printer.side_effect = lambda pid: (
        SimpleNamespace(serial_number=serials[pid], name=f"P{pid}") if pid in serials else None
    )
    with patch("backend.app.services.printer_manager.printer_manager", pm):
        yield pm


class TestApplyMessage:
    def test_state_document_is_read(self, printers):
        service = _service()
        changed = service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))

        assert changed == {7}
        assert service.state_for_printer(7) == {
            "device_id": "AABBCC",
            "online": True,
            "chamber_temp": 41.5,
            "target_temp": 50.0,
            "work_on": True,
            "mode": "auto mode",
            "filament_drying_mode": "pla",
            "drying_running": False,
            "drying_remaining_min": 0.0,
        }

    def test_same_values_again_change_nothing(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        assert service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE)) == set()

    def test_partial_document_keeps_the_other_values(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        service.apply_message("panda_breath/AABBCC/state", json.dumps({"work_on": "OFF"}))

        state = service.state_for_printer(7)
        assert state["work_on"] is False
        assert state["chamber_temp"] == 41.5

    def test_availability_marks_offline(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        assert service.apply_message("panda_breath/AABBCC/availability", "offline") == {7}
        assert service.state_for_printer(7)["online"] is False

    def test_rebinding_updates_both_printers(self, printers):
        """Moved to another printer: the old card loses it, the new one gains it."""
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        changed = service.apply_message("panda_breath/AABBCC/state", json.dumps({"printer_sn": "01P00A999999999"}))

        assert changed == {7, 8}
        assert service.state_for_printer(7) is None
        assert service.state_for_printer(8)["device_id"] == "AABBCC"

    @pytest.mark.parametrize(
        ("topic", "payload"),
        [
            ("panda_breath/AABBCC/state", "not json"),
            ("panda_breath/AABBCC/state", "[1, 2]"),
            ("panda_breath/AABBCC/command", json.dumps({"work_on": "ON"})),
            ("other/AABBCC/state", json.dumps(STATE)),
            ("panda_breath/state", json.dumps(STATE)),
            ("panda_breath//state", json.dumps(STATE)),
        ],
    )
    def test_other_messages_are_ignored(self, printers, topic, payload):
        service = _service()
        assert service.apply_message(topic, payload) == set()
        assert service.devices == {}

    def test_unbound_device_reaches_no_printer(self, printers):
        service = _service()
        state = {**STATE, "printer_sn": ""}
        assert service.apply_message("panda_breath/AABBCC/state", json.dumps(state)) == set()
        assert service.state_for_printer(7) is None
        assert service.get_status({}, set())["devices"][0]["bound"] is False

    def test_serial_matches_regardless_of_case(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps({**STATE, "printer_sn": " 01p00a123456789 "}))
        assert service.state_for_printer(7)["device_id"] == "AABBCC"

    def test_two_devices_on_one_printer_the_last_heard_wins(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        service.apply_message("panda_breath/DDEEFF/state", json.dumps(STATE))
        # The clock may not move between two calls (Windows): the order is set here.
        service.devices["AABBCC"].last_seen = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        service.devices["DDEEFF"].last_seen = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)
        assert service.state_for_printer(7)["device_id"] == "DDEEFF"

    def test_a_retired_units_offline_does_not_hide_the_working_one(self, printers):
        """A retired unit's retained "offline" comes again on every subscribe: it is no
        state, stamps nothing, and an online device goes first (review r1 L2)."""
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        service.apply_message("panda_breath/DDEEFF/state", json.dumps(STATE))
        service.devices["AABBCC"].last_seen = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        retired_seen = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)
        service.devices["DDEEFF"].last_seen = retired_seen

        service.apply_message("panda_breath/DDEEFF/availability", "offline")

        assert service.devices["DDEEFF"].last_seen == retired_seen
        assert service.state_for_printer(7)["device_id"] == "AABBCC"
        assert service.state_for_printer(7)["online"] is True

    def test_disabled_service_shows_nothing(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        service.enabled = False
        assert service.state_for_printer(7) is None
        # The command route and the status of an offline printer look up by serial.
        assert service.device_for_serial("01P00A123456789") is None
        assert service.state_for_serial("01P00A123456789") is None


class TestStatus:
    def test_lists_devices_with_their_printer(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        status = service.get_status({"01P00A123456789": (7, "P7")}, set())

        assert status["enabled"] is True
        [row] = status["devices"]
        assert row["device_id"] == "AABBCC"
        assert row["printer_id"] == 7
        assert row["printer_name"] == "P7"
        assert "printer_sn" not in row

    def test_a_device_of_a_printer_the_caller_may_not_see_is_left_out(self, printers):
        """It is a row of that printer: printer scope (N62) leaves it out, readings and all
        (review r1 M2)."""
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        status = service.get_status({"01P00A999999999": (8, "P8")}, {"01P00A123456789"})

        assert status["devices"] == []

    def test_a_device_bound_to_no_bamdude_printer_stays_unnamed(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        [row] = service.get_status({"01P00A999999999": (8, "P8")}, set())["devices"]

        assert row["bound"] is True
        assert row["printer_id"] is None
        assert row["printer_name"] is None


class TestLostBroker:
    def test_devices_count_as_offline_without_the_broker(self, printers):
        """Nothing reaches the device then, so its last values are stale."""
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        service._on_disconnect(None, None, 0)

        assert service.state_for_printer(7)["online"] is False
        printers.schedule_status_broadcast.assert_called_with(7)

    async def test_switching_off_refreshes_the_cards(self, printers):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        printers.schedule_status_broadcast.reset_mock()

        await service.configure({"mqtt_enabled": True, "panda_breath_enabled": False, "mqtt_broker": "b"})

        printers.schedule_status_broadcast.assert_called_once_with(7)
        assert service.state_for_printer(7) is None


class TestConfigure:
    @pytest.mark.parametrize(
        "settings",
        [
            {"mqtt_enabled": False, "panda_breath_enabled": True, "mqtt_broker": "b"},
            {"mqtt_enabled": True, "panda_breath_enabled": False, "mqtt_broker": "b"},
            {"mqtt_enabled": True, "panda_breath_enabled": True, "mqtt_broker": ""},
        ],
    )
    async def test_off_unless_mqtt_and_panda_breath_are_on(self, printers, settings):
        service = _service()
        service.apply_message("panda_breath/AABBCC/state", json.dumps(STATE))
        with patch.object(service, "_connect") as connect:
            await service.configure(settings)

        connect.assert_not_called()
        assert service.enabled is False
        assert service.devices == {}

    async def test_on_connects_to_the_relay_broker(self):
        service = PandaBreathService()
        with patch.object(service, "_connect") as connect:
            await service.configure(ON)

        connect.assert_called_once()
        assert service.enabled is True
        assert (service._broker, service._port) == ("broker", 1884)

    async def test_the_same_settings_again_keep_the_connection(self):
        service = PandaBreathService()

        async def connect():
            service.client = MagicMock()

        with patch.object(service, "_connect", side_effect=connect) as connect_mock:
            await service.configure(ON)
            with patch.object(service, "disconnect") as disconnect:
                await service.configure(dict(ON))

        assert connect_mock.call_count == 1
        disconnect.assert_not_called()

    async def test_a_changed_certificate_check_reconnects(self, printers):
        """``mqtt_tls_verify`` is part of the connection, as for the relay."""
        service = PandaBreathService()

        async def connect():
            service.client = MagicMock()

        async def disconnect(timeout: float = 0):
            service.client = None

        with (
            patch.object(service, "_connect", side_effect=connect) as connect_mock,
            patch.object(service, "disconnect", side_effect=disconnect) as disconnect_mock,
        ):
            await service.configure({**ON, "mqtt_use_tls": True, "mqtt_tls_verify": False})
            await service.configure({**ON, "mqtt_use_tls": True, "mqtt_tls_verify": True})

        assert connect_mock.call_count == 2
        disconnect_mock.assert_called_once()

    async def test_tls_goes_through_the_relays_broker_tls(self):
        service = PandaBreathService()
        client = MagicMock()
        with (
            patch("backend.app.services.panda_breath.mqtt.Client", return_value=client),
            patch("backend.app.services.mqtt_relay.configure_broker_tls") as tls,
        ):
            await service.configure({**ON, "mqtt_use_tls": True, "mqtt_tls_verify": True})

        tls.assert_called_once_with(client, verify=True)
        client.connect_async.assert_called_once_with("broker", 1884, 60)
        client.loop_start.assert_called_once()

    def test_subscribes_to_state_and_availability(self):
        service = PandaBreathService()
        client = MagicMock()
        service.client = client
        service._on_connect(client, None, {}, 0)

        topics = [c.args[0] for c in client.subscribe.call_args_list]
        assert topics == ["panda_breath/+/state", "panda_breath/+/availability"]


class TestAReplacedClient:
    """A callback of the client a save replaced may still be running on its old thread
    (review r1 L1): it changes nothing."""

    def test_its_connect_neither_connects_nor_subscribes(self):
        service = PandaBreathService()
        service.client = MagicMock()
        old = MagicMock()

        service._on_connect(old, None, {}, 0)

        assert service.connected is False
        old.subscribe.assert_not_called()

    def test_its_message_brings_back_no_device(self, printers):
        service = _service()
        service.client = MagicMock()
        msg = MagicMock(topic="panda_breath/AABBCC/state", payload=json.dumps(STATE).encode())

        service._on_message(MagicMock(), None, msg)

        assert service.devices == {}
        printers.schedule_status_broadcast.assert_not_called()

    def test_its_disconnect_leaves_the_new_connection(self):
        service = _service()
        service.client = MagicMock()

        service._on_disconnect(MagicMock(), None, 0)

        assert service.connected is True

    async def test_a_message_in_flight_across_a_save_brings_back_no_device(self, printers):
        """The old client's thread was already taking a message when the save replaced the
        client, and was switched out before the device lock (review r2): the fence is asked
        under the lock, so the device of the old broker does not come back."""
        service = _service()
        old = MagicMock()
        service.client = old
        reading, saved = threading.Event(), threading.Event()

        class InFlight:
            payload = json.dumps(STATE).encode()

            @property
            def topic(self):
                reading.set()
                saved.wait(EVENTUALLY)
                return "panda_breath/AABBCC/state"

        thread = threading.Thread(target=service._on_message, args=(old, None, InFlight()))
        thread.start()
        assert reading.wait(EVENTUALLY)
        with patch("backend.app.services.panda_breath.mqtt.Client", return_value=MagicMock()):
            await service.configure(ON)
        saved.set()
        thread.join(EVENTUALLY)

        assert service.client is not old
        assert service.devices == {}
        printers.schedule_status_broadcast.assert_not_called()

    async def test_a_connect_in_flight_across_a_save_sets_nothing(self):
        """The same for the old client's connect: it neither says connected nor subscribes."""
        service = _service()
        old = MagicMock()
        service.client = old
        reading, saved = threading.Event(), threading.Event()

        class Success:
            @property
            def value(self):
                reading.set()
                saved.wait(EVENTUALLY)
                return 0

        thread = threading.Thread(target=service._on_connect, args=(old, None, {}, Success()))
        thread.start()
        assert reading.wait(EVENTUALLY)
        new = MagicMock()
        with patch("backend.app.services.panda_breath.mqtt.Client", return_value=new):
            await service.configure(ON)
        saved.set()
        thread.join(EVENTUALLY)

        assert service.client is new
        assert service.connected is False
        old.subscribe.assert_not_called()


class TestDisconnect:
    async def test_the_client_is_retired_never_stopped_on_the_loop(self):
        """``loop_stop()`` joins without a bound (upstream #3068): the client is handed
        to ``retire_paho_client`` instead."""
        service = _service()
        client = MagicMock()
        service.client = client
        with patch("backend.app.services.panda_breath.retire_paho_client") as retire:
            await service.disconnect()

        client.disconnect.assert_called_once()
        retire.assert_called_once_with(client, "panda-breath")
        client.loop_stop.assert_not_called()
        assert service.client is None
        assert service.connected is False


class TestSendCommand:
    async def test_publishes_one_value_on_the_device_command_topic(self):
        service = _service()
        service.client = MagicMock()
        service.client.publish.return_value = MagicMock(rc=0)

        assert await service.send_command("AABBCC", "mode", "filament drying") is True
        service.client.publish.assert_called_once_with(
            "panda_breath/AABBCC/command", json.dumps({"mode": "filament drying"}), qos=1, retain=False
        )

    async def test_published_off_the_event_loop(self):
        service = _service()
        service.client = MagicMock()
        threads = []

        def publish(*args, **kwargs):
            threads.append(threading.get_ident())
            return MagicMock(rc=0)

        service.client.publish.side_effect = publish
        assert await service.send_command("AABBCC", "work_on", "ON") is True
        assert threads and threads[0] != threading.get_ident()

    async def test_not_connected_sends_nothing(self):
        service = _service()
        service.client = MagicMock()
        service.connected = False

        assert await service.send_command("AABBCC", "work_on", "OFF") is False
        service.client.publish.assert_not_called()

    async def test_a_refused_or_failed_publish_is_not_sent(self):
        service = _service()
        service.client = MagicMock()
        service.client.publish.return_value = MagicMock(rc=4)
        assert await service.send_command("AABBCC", "work_on", "OFF") is False

        service.client.publish.side_effect = RuntimeError("socket gone")
        assert await service.send_command("AABBCC", "work_on", "OFF") is False


class TestStatusBroadcast:
    def test_a_change_pushes_the_printer_status(self, printers):
        service = _service()
        msg = MagicMock(topic="panda_breath/AABBCC/state", payload=json.dumps(STATE).encode())
        service._on_message(None, None, msg)

        printers.schedule_status_broadcast.assert_called_once_with(7)


class TestWebSocketStatus:
    def test_printer_status_payload_carries_the_device(self):
        """The card is fed over the WebSocket; without the key there a merge
        would keep a device that has gone away."""
        from backend.app.services.bambu_mqtt import PrinterState
        from backend.app.services.printer_manager import printer_state_to_dict

        with patch("backend.app.services.printer_manager.panda_breath_service") as service:
            service.state_for_printer.return_value = {"device_id": "AABBCC"}
            assert printer_state_to_dict(PrinterState(), 7)["panda_breath"] == {"device_id": "AABBCC"}
            service.state_for_printer.return_value = None
            assert printer_state_to_dict(PrinterState(), 7)["panda_breath"] is None
        service.state_for_printer.assert_called_with(7)

    def test_the_push_carries_it_to_a_reader_of_the_printer(self):
        """``live_projection`` keeps only the fields it names: without ``panda_breath`` there
        the push dropped it and the tile moved only with the REST poll (review r1 H1)."""
        from backend.app.services import live_projection
        from backend.app.services.live_authority import Entitlements

        device = {"device_id": "AABBCC", "online": True, "chamber_temp": 41.5}
        prepared = live_projection.PreparedEvent(
            {"type": "printer_status", "printer_id": 7, "data": {"connected": True, "panda_breath": device}}
        )
        reader = Entitlements(frozenset({"printers:read"}), None, 1, "account")

        assert live_projection.shape(prepared, reader)["data"]["panda_breath"] == device


# Payloads anything that may publish on the broker can send (review r1 M1).
HUGE = "1" + "0" * 400  # float() overflows
PAST_DIGIT_LIMIT = "1" + "0" * 5000  # json.loads refuses past Python's int digit limit
DEEP = "[" * 100_000 + "]" * 100_000  # RecursionError in json.loads


class TestUntrustedPayloads:
    """An exception out of a paho callback ends its network thread for good, and the
    service would go on saying it is connected. Nothing a publisher sends may do that."""

    @pytest.mark.parametrize(
        "payload",
        [
            '{"chamber_temp": ' + HUGE + "}",
            '{"chamber_temp": ' + PAST_DIGIT_LIMIT + "}",
            '{"mode": ' + PAST_DIGIT_LIMIT + "}",
            DEEP,
            '{"chamber_temp": NaN, "target_temp": Infinity, "drying_remaining_min": -Infinity}',
            '{"chamber_temp": 1e400}',
            '{"mode": ["auto mode"], "work_on": {"x": 1}, "printer_sn": [1]}',
        ],
    )
    def test_a_malformed_state_neither_raises_nor_stores_a_non_finite_reading(self, printers, payload):
        service = _service()
        msg = MagicMock(topic="panda_breath/AABBCC/state", payload=payload.encode())

        service._on_message(None, None, msg)  # must not raise

        device = service.devices.get("AABBCC")
        if device is not None:
            for value in (device.chamber_temp, device.target_temp, device.drying_remaining_min):
                assert value is None or math.isfinite(value)
            assert device.mode is None or isinstance(device.mode, str)
        # The Settings status (a raw dict) and the WebSocket frame both serialise.
        json.dumps(service.get_status({}, set()), allow_nan=False)

        # And the next ordinary state is still heard.
        service._on_message(
            None, None, MagicMock(topic="panda_breath/AABBCC/state", payload=json.dumps(STATE).encode())
        )
        assert service.state_for_printer(7)["chamber_temp"] == 41.5

    def test_an_unexpected_failure_is_said_once_and_not_raised(self, printers, caplog):
        service = _service()
        msg = MagicMock(topic="panda_breath/AABBCC/state", payload=json.dumps(STATE).encode())
        caplog.set_level(logging.DEBUG, logger="backend.app.services.panda_breath")

        with patch.object(service, "_take", side_effect=RuntimeError("boom")):
            service._on_message(None, None, msg)
            service._on_message(None, None, msg)

        warned = [r for r in caplog.records if r.levelno == logging.WARNING and "was not taken" in r.getMessage()]
        assert len(warned) == 1
        assert "panda_breath/AABBCC/state" in warned[0].getMessage()
