"""A failed paho reconnect is said once per outage and kept for the watchdog (upstream #3946).

paho retries a lost connection on its own network thread and reports each failed attempt
through ``on_connect_fail``, inside its ``except OSError``. Nothing listened, so a printer
whose reconnect kept failing was silent in the log until the watchdog rebuilt the session –
and the watchdog could only name "none recorded". And a client whose network thread had
ended was indistinguishable from one still retrying.
"""

from __future__ import annotations

import logging
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.services import bambu_mqtt


@pytest.fixture
def client():
    c = bambu_mqtt.BambuMQTTClient("192.0.2.1", "SN-CF", "fake")
    c._client = SimpleNamespace(_thread=None)
    return c


def _fail(client, paho, error: BaseException | None):
    """paho calls ``on_connect_fail`` inside the ``except`` around the attempt."""
    if error is None:
        client._on_connect_fail(paho, None)
        return
    try:
        raise error
    except OSError:
        client._on_connect_fail(paho, None)


def _subscribing_paho():
    paho = MagicMock()
    paho.subscribe.return_value = (0, 1)
    return paho


def test_the_first_failure_of_an_outage_is_said_once_and_kept(client, caplog) -> None:
    caplog.set_level(logging.INFO, logger=bambu_mqtt.__name__)
    for _ in range(4):
        _fail(client, client._client, ConnectionRefusedError(111, "Connection refused"))

    said = [r for r in caplog.records if "reconnect attempt failed" in r.getMessage()]
    assert len(said) == 1
    assert said[0].levelname == "INFO"
    assert "ConnectionRefusedError" in said[0].getMessage()
    assert client._connect_failures == 4
    assert client._last_connect_error.startswith("ConnectionRefusedError:")


def test_a_failure_with_no_error_in_hand_is_still_counted(client) -> None:
    _fail(client, client._client, None)
    assert client._connect_failures == 1
    assert client._last_connect_error == "no error reported"


def test_a_retired_clients_failure_is_not_this_connections(client, caplog) -> None:
    caplog.set_level(logging.INFO, logger=bambu_mqtt.__name__)
    retired = SimpleNamespace(_thread=None)
    _fail(client, retired, TimeoutError("timed out"))
    assert client._connect_failures == 0
    assert client._last_connect_error is None
    assert not [r for r in caplog.records if "reconnect attempt failed" in r.getMessage()]


def test_the_reconnect_says_how_many_attempts_failed_and_starts_a_new_outage(client, caplog) -> None:
    caplog.set_level(logging.INFO, logger=bambu_mqtt.__name__)
    for _ in range(3):
        _fail(client, client._client, ConnectionRefusedError(111, "Connection refused"))

    paho = _subscribing_paho()
    client._client = paho
    client._on_connect(paho, None, None, 0)

    assert any("reconnected after 3 failed attempt(s)" in r.getMessage() for r in caplog.records)
    assert client._connect_failures == 0

    caplog.clear()
    _fail(client, paho, ConnectionRefusedError(111, "Connection refused"))
    assert len([r for r in caplog.records if "reconnect attempt failed" in r.getMessage()]) == 1


def test_a_clean_connect_says_nothing_about_failures(client, caplog) -> None:
    caplog.set_level(logging.INFO, logger=bambu_mqtt.__name__)
    paho = _subscribing_paho()
    client._client = paho
    client._on_connect(paho, None, None, 0)
    assert not [r for r in caplog.records if "failed attempt" in r.getMessage()]


def test_connect_wires_the_callback() -> None:
    from unittest.mock import patch

    c = bambu_mqtt.BambuMQTTClient("192.0.2.1", "SN-W", "fake")
    with patch.object(bambu_mqtt.mqtt, "Client"):
        c.connect()
    assert c._client.on_connect_fail == c._on_connect_fail


def test_network_thread_alive_reads_the_paho_thread() -> None:
    c = bambu_mqtt.BambuMQTTClient("192.0.2.1", "SN-T", "fake")
    assert c.network_thread_alive() is False, "no paho client yet"
    c._client = SimpleNamespace(_thread=None)
    assert c.network_thread_alive() is False, "paho clears _thread when its loop ends"

    ended = threading.Thread(target=lambda: None)
    ended.start()
    ended.join()
    c._client = SimpleNamespace(_thread=ended)
    assert c.network_thread_alive() is False

    stop = threading.Event()
    running = threading.Thread(target=stop.wait, daemon=True)
    running.start()
    try:
        c._client = SimpleNamespace(_thread=running)
        assert c.network_thread_alive() is True
    finally:
        stop.set()
        running.join()


def test_network_thread_alive_and_the_failure_on_the_real_paho() -> None:
    """Both read paho internals — ``_thread`` and the ``except OSError`` around an attempt — so
    they are pinned against the installed paho, not a stand-in: an upgrade that renamed
    ``_thread`` would make every silent disconnected client look stopped and be rebuilt."""
    import socket

    from backend.tests.bounds import EVENTUALLY

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()  # nothing listens there: every attempt is refused

    c = bambu_mqtt.BambuMQTTClient("127.0.0.1", "SN-R", "fake")
    paho = bambu_mqtt.mqtt.Client(callback_api_version=bambu_mqtt.mqtt.CallbackAPIVersion.VERSION2, client_id="t-r")
    failed = threading.Event()

    def on_connect_fail(client, userdata):
        c._on_connect_fail(client, userdata)
        failed.set()

    paho.on_connect_fail = on_connect_fail
    paho.reconnect_delay_set(min_delay=1, max_delay=1)
    c._client = paho
    assert c.network_thread_alive() is False, "no loop started yet"

    paho.connect_async("127.0.0.1", port, 30)
    paho.loop_start()
    thread = paho._thread
    try:
        assert failed.wait(EVENTUALLY), "paho reported no failed attempt"
        assert c.network_thread_alive() is True, "retrying between attempts is not stopped"
        assert c._last_connect_error and c._last_connect_error.startswith("ConnectionRefusedError")
    finally:
        paho.disconnect()
        thread.join(EVENTUALLY)
    assert not thread.is_alive()
    assert c.network_thread_alive() is False, "paho clears _thread when its loop ends"
