"""Whether the slicer trusts a virtual printer's certificate (upstream #4030).

A slicer without the BamDude CA ends the TLS handshake with an alert. ``start_server(ssl=...)`` drops
that silently, so the listeners run the handshake in ``tls_trust.tls_handler``: a refusal is logged and
remembered, and the setup check can say so. Real handshakes against the production certificates.
"""

import asyncio
import contextlib
import logging
import socket
import ssl
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services.virtual_printer import tls_trust
from backend.app.services.virtual_printer.bind_server import BindServer
from backend.app.services.virtual_printer.certificate import CertificateService
from backend.app.services.virtual_printer.diagnostic import run_vp_diagnostic, slicer_trust_check
from backend.app.services.virtual_printer.lifecycle import TLS_CLOSE_GRACE, TLS_HANDSHAKE_TIMEOUT
from backend.app.services.virtual_printer.mqtt_server import SimpleMQTTServer
from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

SERIAL = "01P00A391800001"
LOOP = "127.0.0.1"
UNKNOWN_CA = "TLSV1_ALERT_UNKNOWN_CA"


@pytest.fixture(autouse=True)
def _nothing_known():
    tls_trust.reset()
    yield
    tls_trust.reset()


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    """This installation's certificate, and another installation's CA."""

    def make(name) -> CertificateService:
        service = CertificateService(cert_dir=tmp_path_factory.mktemp(name), serial=SERIAL)
        service.generate_certificates()
        return service

    return SimpleNamespace(ours=make("ours"), other=make("other"))


def server_context(service: CertificateService) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(service.cert_path), str(service.key_path))
    return context


def client_context(ca_path: Path, version=None) -> ssl.SSLContext:
    # Verifies the chain as a slicer does; the certificate names a LAN address, not 127.0.0.1.
    context = ssl.create_default_context(cafile=str(ca_path))
    context.check_hostname = False
    if version is not None:
        context.minimum_version = context.maximum_version = version
    return context


def refuse(port: int, ca_path: Path, version=None) -> None:
    """A slicer without this CA, on a blocking socket as slicers use: OpenSSL sends its alert before the close."""
    with socket.create_connection((LOOP, port)) as raw, pytest.raises(ssl.SSLCertVerificationError):
        client_context(ca_path, version).wrap_socket(raw)


@contextlib.asynccontextmanager
async def serving(context, handled=None):
    async def handler(reader, writer):
        if handled is not None:
            handled.append(await reader.readexactly(4))
            writer.write(b"pong")
            await writer.drain()
        writer.close()

    # The port is only known once the listener is bound; the record needs a name of its own.
    server = await asyncio.start_server(tls_trust.tls_handler(context, handler, LOOP, 8883, "test"), LOOP, 0)
    async with server:
        yield server.sockets[0].getsockname()[1]


async def until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def test_a_slicer_with_the_ca_is_served_and_remembered(certs):
    handled = []
    async with serving(server_context(certs.ours), handled) as port:
        reader, writer = await asyncio.open_connection(LOOP, port, ssl=client_context(certs.ours.ca_cert_path))
        writer.write(b"ping")
        assert await reader.readexactly(4) == b"pong"
        writer.close()
    assert handled == [b"ping"]
    check = slicer_trust_check(LOOP)
    assert check.status == "pass" and check.params["client"] == LOOP


@pytest.mark.parametrize("version", [ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3])
async def test_a_slicer_without_the_ca_is_remembered_and_logged_once(certs, caplog, version):
    handled = []
    async with serving(server_context(certs.ours), handled) as port:
        with caplog.at_level(logging.WARNING, logger=tls_trust.logger.name):
            await asyncio.to_thread(refuse, port, certs.other.ca_cert_path, version)
            await until(lambda: slicer_trust_check(LOOP).status == "fail")
            first = slicer_trust_check(LOOP).params["at"]
            # A slicer tries again every few seconds: the time moves on, the log does not repeat itself.
            await asyncio.to_thread(refuse, port, certs.other.ca_cert_path, version)
            await until(lambda: slicer_trust_check(LOOP).params["at"] != first)
    assert handled == []
    said = [r.getMessage() for r in caplog.records if "refused this virtual printer's certificate" in r.getMessage()]
    assert len(said) == 1 and UNKNOWN_CA in said[0] and LOOP in said[0]


def test_two_computers_trying_in_turn_are_each_named_once(caplog):
    key = ("10.0.0.5", 8883)
    with caplog.at_level(logging.WARNING, logger=tls_trust.logger.name):
        for _ in range(5):
            for client in ("10.0.0.7", "10.0.0.8"):
                tls_trust._note_refusal(key, "MQTT", client, UNKNOWN_CA)
        assert [r.args[1] for r in caplog.records] == ["10.0.0.7", "10.0.0.8"]
        tls_trust._note_success(key, "10.0.0.7")  # it has the CA now; refusing again is news
        for client in ("10.0.0.7", "10.0.0.8"):
            tls_trust._note_refusal(key, "MQTT", client, UNKNOWN_CA)
    assert [r.args[1] for r in caplog.records][2:] == ["10.0.0.7"]


async def test_a_port_probe_and_plain_data_say_nothing_about_trust(certs, caplog):
    async with serving(server_context(certs.ours)) as port:
        with caplog.at_level(logging.WARNING):
            _, writer = await asyncio.open_connection(LOOP, port)  # the setup check's own probe
            writer.close()
            reader, writer = await asyncio.open_connection(LOOP, port)
            writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            with contextlib.suppress(OSError):
                await reader.read()
            writer.close()
            await asyncio.sleep(0.1)
    assert slicer_trust_check(LOOP).status == "skip"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def event(seconds_ago, client="10.0.0.7", reason=None):
    return tls_trust.TlsEvent(time.time() - seconds_ago, client, reason)


def test_the_latest_handshake_of_a_port_decides():
    key = ("10.0.0.5", 8883)
    tls_trust._completed[key] = event(60, "10.0.0.9")
    tls_trust._refused[key] = event(10, reason=UNKNOWN_CA)
    check = slicer_trust_check("10.0.0.5")
    assert (check.status, check.params["client"]) == ("fail", "10.0.0.7")
    assert check.params["at"].endswith("+00:00")
    tls_trust._completed[key] = event(1)  # the CA was imported and the slicer came back
    assert slicer_trust_check("10.0.0.5").status == "pass"


def test_discovery_accepting_any_certificate_does_not_hide_a_refusal_on_control():
    """The slicer asks the discovery port again and again, and may not check its certificate."""
    tls_trust._refused[("10.0.0.5", 8883)] = event(10, reason=UNKNOWN_CA)
    tls_trust._completed[("10.0.0.5", 3002)] = event(1)
    assert slicer_trust_check("10.0.0.5").status == "fail"


def test_a_control_session_after_a_refused_discovery_is_trust():
    tls_trust._refused[("10.0.0.5", 3002)] = event(10, reason=UNKNOWN_CA)
    assert slicer_trust_check("10.0.0.5").status == "fail"
    tls_trust._completed[("10.0.0.5", 8883)] = event(1)
    assert slicer_trust_check("10.0.0.5").status == "pass"


def test_discovery_alone_proves_no_trust():
    tls_trust._completed[("10.0.0.5", 3002)] = event(1)
    assert slicer_trust_check("10.0.0.5").status == "skip"


def test_nothing_is_said_before_a_slicer_came_or_for_another_address():
    tls_trust._refused[("10.0.0.6", 8883)] = event(10, reason=UNKNOWN_CA)
    assert slicer_trust_check("10.0.0.5").status == "skip"
    assert slicer_trust_check(None).status == "skip"


def test_a_listener_that_starts_again_forgets_what_its_last_certificate_met(certs):
    tls_trust._refused[(LOOP, 8883)] = event(10, reason=UNKNOWN_CA)
    tls_trust._completed[(LOOP, 8883)] = event(20)
    tls_trust._completed[(LOOP, 3002)] = event(20)
    tls_trust.tls_handler(server_context(certs.ours), AsyncMock(), LOOP, 8883, "test")
    assert not tls_trust._refused and set(tls_trust._completed) == {(LOOP, 3002)}


async def test_the_setup_check_names_a_refusal_only_for_a_running_printer(monkeypatch, tmp_path):
    tls_trust._refused[(LOOP, 8883)] = event(10, reason=UNKNOWN_CA)
    monkeypatch.setattr("backend.app.services.virtual_printer.diagnostic._check_port", AsyncMock(return_value=True))
    certificate = tmp_path / "c.pem"
    certificate.write_text("x")
    vp = SimpleNamespace(
        id=1, name="VP", mode="archive", enabled=True, bind_ip=LOOP, access_code="12345678", target_printer_id=None
    )
    running = SimpleNamespace(is_running=True, cert_path=certificate)
    result = await run_vp_diagnostic(vp, running)
    assert [c.status for c in result.checks if c.id == "slicer_trust"] == ["fail"]
    assert result.overall == "problems"
    result = await run_vp_diagnostic(vp, None)
    assert [c.status for c in result.checks if c.id == "slicer_trust"] == ["skip"]


# --- every slicer-facing TLS listener runs its handshake there, inside the same time limits -----------


def handed_over(start_server) -> dict:
    """port -> handler, of the listeners a start opened."""
    for call in start_server.await_args_list:
        assert call.kwargs.get("ssl") is None, "a listener started with ssl= drops a refusal silently"
    return {call.args[2]: call.args[0].__qualname__.startswith("tls_handler") for call in start_server.await_args_list}


@pytest.mark.parametrize("listener", ["mqtt", "bind", "proxy"])
async def test_the_listeners_run_their_handshake_in_tls_handler(certs, listener):
    cert, key = certs.ours.cert_path, certs.ours.key_path
    if listener == "mqtt":
        server = SimpleMQTTServer(serial=SERIAL, access_code="12345678", cert_path=cert, key_path=key)
        expected = {8883: True}
    elif listener == "bind":
        server = BindServer(SERIAL, "C12", "vp", bind_address=LOOP, cert_path=cert, key_path=key)
        expected = {3000: False, 3002: True}
    else:
        server = TLSProxy("MQTT", 8883, "192.0.2.10", 8883, str(cert), str(key), bind_address=LOOP)
        expected = {8883: True}
    fake = AsyncMock()
    fake.return_value.__aenter__.return_value = fake.return_value
    fake.return_value.close = lambda: None
    fake.return_value.serve_forever = AsyncMock(side_effect=asyncio.CancelledError)
    with patch("asyncio.start_server", fake), contextlib.suppress(asyncio.CancelledError):
        await server.start()
    assert handed_over(fake) == expected


async def test_the_handshake_keeps_the_listeners_time_limits(certs):
    writer = SimpleNamespace(
        get_extra_info=lambda _: (LOOP, 1),
        start_tls=AsyncMock(side_effect=ConnectionAbortedError()),
        close=lambda: None,
    )
    handler = AsyncMock()
    context = server_context(certs.ours)
    await tls_trust.tls_handler(context, handler, LOOP, 8883, "test")(None, writer)
    writer.start_tls.assert_awaited_once_with(
        context, ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT, ssl_shutdown_timeout=TLS_CLOSE_GRACE
    )
    handler.assert_not_awaited()
