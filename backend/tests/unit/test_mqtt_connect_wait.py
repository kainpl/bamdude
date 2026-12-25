"""An MQTT connect waits for the broker's answer, not for a fixed second (upstream 23bdf31e4).

Both MQTT services slept 1 s after ``loop_start`` before looking whether the broker had answered; a start-up
and every save of the settings paid that second for each of them, with a broker that answers in milliseconds.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock, patch

import paho.mqtt.client as mqtt
import pytest

from backend.app.services.mqtt_relay import MQTTRelayService
from backend.app.services.mqtt_smart_plug import MQTTSmartPlugService


def _relay():
    service = MQTTRelayService()
    return service, lambda: service.configure({"mqtt_enabled": True, "mqtt_broker": "broker.test", "mqtt_port": 1883})


def _plugs():
    service = MQTTSmartPlugService()
    return service, lambda: service.configure({"mqtt_enabled": True, "mqtt_broker": "broker.test", "mqtt_port": 1883})


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [_relay, _plugs])
@pytest.mark.parametrize(("answers", "at_most", "at_least"), [(True, 0.6, 0.0), (False, 5.0, 0.9)])
async def test_the_wait_ends_with_the_brokers_answer(make, answers, at_most, at_least):
    service, connect = make()
    client = MagicMock()
    loop = asyncio.get_running_loop()
    if answers:
        client.loop_start.side_effect = lambda: loop.call_later(
            0.05, lambda: client.on_connect(client, None, {}, 0, None)
        )
    with patch.object(mqtt, "Client", return_value=client):
        started = time.monotonic()
        assert await connect() is True
        took = time.monotonic() - started
    assert service.connected is answers
    assert at_least <= took < at_most
