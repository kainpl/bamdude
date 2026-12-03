"""A G-code command is "sent" only when paho took it, and its answer is waited for under its own id.

Three findings of the MQTT command audit (vault ``mqtt-command-lifecycle-audit-2026-10-03``):

- F02: ``send_gcode`` returned True whatever ``publish`` answered. A publish paho could not hand to
  the socket (rc 4, no connection) is queued, and the connect handler drains that queue — the
  command never arrives, yet the jog, the Home or the macro reported it sent.
- F05: the macro executor published first and registered its ACK listener afterwards, under the
  counter's value read after the publish. An answer that arrived while ``publish`` was returning
  found no listener, and the macro the printer had accepted timed out.
- F04: the legacy ``extrusion_cali_set`` writer reused the counter's current value, i.e. the id of
  the previous command — often ``set_kprofile``'s, which waits for its own ACK under that id.
"""

from __future__ import annotations

import json
import threading
from unittest.mock import MagicMock

import paho.mqtt.client as mqtt
import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.macro_executor import send_macro_and_await_ack


def _info(rc: int = mqtt.MQTT_ERR_SUCCESS, mid: int = 1) -> MagicMock:
    info = MagicMock()
    info.rc = rc
    info.mid = mid
    return info


def _client() -> BambuMQTTClient:
    c = BambuMQTTClient.__new__(BambuMQTTClient)
    c.serial_number = "01P00A000000000"
    c._sequence_id = 0
    c._ack_listeners = {}
    c._mid_by_sequence = {}
    c._pending_cali_acks = {}
    c._client = MagicMock()
    c._client.publish.return_value = _info()
    c.state = MagicMock()
    c.state.connected = True
    c.state.macro_executing = None
    return c


def _published(c: BambuMQTTClient) -> list[dict]:
    return [json.loads(call[0][1])["print"] for call in c._client.publish.call_args_list]


class TestSendGcodeReportsWhatPahoDid:
    def test_an_accepted_publish_is_sent(self):
        c = _client()
        assert c.send_gcode("G28") is True
        assert c._mid_by_sequence == {"1": 1}

    def test_a_refused_publish_is_not_sent_and_is_withdrawn(self):
        c = _client()
        c._client.publish.return_value = _info(rc=mqtt.MQTT_ERR_NO_CONN, mid=7)
        c._client._out_messages = {7: object()}
        assert c.send_gcode("G28") is False
        # Not left to go out after a reconnect, and not tracked as in flight.
        assert c._client._out_messages == {}
        assert c._mid_by_sequence == {}

    def test_a_refused_publish_takes_its_listener_back(self):
        c = _client()
        c._client.publish.return_value = _info(rc=mqtt.MQTT_ERR_QUEUE_SIZE)
        assert c.send_gcode_awaiting_ack("G28", threading.Event(), {}) is None
        assert c._ack_listeners == {}

    def test_a_disconnected_client_publishes_nothing(self):
        c = _client()
        c.state.connected = False
        assert c.send_gcode("G28") is False
        assert c.send_gcode_awaiting_ack("G28", threading.Event(), {}) is None
        c._client.publish.assert_not_called()


class TestTheAnswerIsAwaitedUnderTheCommandsOwnId:
    def test_the_listener_is_registered_before_the_publish(self):
        c = _client()
        seen_at_publish: list[dict] = []

        def publish(topic, payload, qos=0):
            seen_at_publish.append(dict(c._ack_listeners))
            return _info()

        c._client.publish.side_effect = publish
        event, result = threading.Event(), {}
        seq = c.send_gcode_awaiting_ack("G28", event, result)
        assert seq == _published(c)[0]["sequence_id"] == "1"
        assert seen_at_publish == [{"1": (event, result)}]

    @pytest.mark.asyncio
    async def test_a_macro_answered_during_the_publish_is_not_a_timeout(self):
        """The printer's ACK lands on paho's thread before publish() has returned."""
        c = _client()

        def publish(topic, payload, qos=0):
            seq = json.loads(payload)["print"]["sequence_id"]
            # What the MQTT thread's router does with a gcode_line answer.
            event, result = c._ack_listeners.pop(seq)
            result["success"], result["reason"] = True, ""
            event.set()
            return _info()

        c._client.publish.side_effect = publish
        ok, message = await send_macro_and_await_ack(c, "G28", "Start Sequence", "X1C")
        assert (ok, message) == (True, "")
        assert c.state.macro_executing == "Start Sequence"  # cleared later by the stg_cur transition

    @pytest.mark.asyncio
    async def test_a_macro_paho_refused_fails_at_once(self):
        c = _client()
        c._client.publish.return_value = _info(rc=mqtt.MQTT_ERR_NO_CONN)
        ok, _ = await send_macro_and_await_ack(c, "G28", "Start Sequence", "X1C")
        assert ok is False
        assert c.state.macro_executing is None
        assert c._ack_listeners == {}


class TestTheLegacyKWriterHasAnIdOfItsOwn:
    def test_it_does_not_reuse_the_previous_writes_id(self):
        c = _client()
        c.tray_layout = lambda: MagicMock(direct_rack=False)
        pending = c.set_kprofile(filament_id="GFA00", name="PLA", k_value="0.020000")
        assert c.extrusion_cali_set(tray_id=0, k_value=0.02) is True
        legacy = _published(c)[-1]
        assert legacy["command"] == "extrusion_cali_set"
        assert legacy["sequence_id"] != pending
        # Its answer can no longer land in the pending write's slot.
        assert legacy["sequence_id"] not in c._pending_cali_acks
