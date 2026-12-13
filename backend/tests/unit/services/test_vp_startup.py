"""VP startup failures must release listeners and the real-printer bridge."""

import asyncio
import logging
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.app.services.virtual_printer import manager as vp_manager
from backend.app.services.virtual_printer.mqtt_bridge import MQTTBridge
from backend.app.services.virtual_printer.tcp_proxy import TCPProxy
from backend.tests.bounds import EVENTUALLY


@pytest.fixture
def startup(tmp_path, monkeypatch):
    services = []
    modes = {}
    entered = asyncio.Event()
    client = SimpleNamespace(
        ip_address="192.0.2.20",
        model="P2S",
        serial_number="22E000000000001",
        access_code="pr1nterCode",  # synthetic
        state=SimpleNamespace(connected=False),
        register_raw_message_handler=Mock(),
        unregister_raw_message_handler=Mock(),
    )

    class Listener:
        def __init__(self, name, **kwargs):
            self.kwargs = kwargs
            self.name = name
            self.bind_address = kwargs.get("bind_address", "192.0.2.10")
            self.ready = asyncio.Event()
            self.closed = False
            services.append(self)

        async def start(self):
            entered.set()
            try:
                mode = modes.get(self.name, "ready")
                if mode == "exit":  # Real services catch their own bind error.
                    return
                if mode == "raise":
                    raise OSError("simulated bind failure")
                if mode != "stall":
                    self.ready.set()
                if mode == "ready_exit":
                    return
                await asyncio.Event().wait()
            finally:
                await self.stop()

        async def stop(self):
            self.closed = True
            self.ready.clear()

        def close_admission(self):
            self.ready.clear()

        @property
        def connections(self):
            return SimpleNamespace(cuts=0)

        def set_bridge(self, bridge):
            self.bridge = bridge

    for name in ("VirtualPrinterFTPServer", "SimpleMQTTServer", "BindServer", "VirtualPrinterSSDPServer", "TCPProxy"):
        # TCPProxy receives its own name keyword.
        def factory(_name=name, **kwargs):
            kwargs.pop("name", None)
            return Listener(_name, **kwargs)

        monkeypatch.setattr(vp_manager, name, factory)

    instance = vp_manager.VirtualPrinterInstance(
        vp_id=7,
        name="Startup VP",
        mode="file_manager",
        model="N7",
        access_code="12345678",
        serial_suffix="391800007",
        bind_ip="192.0.2.10",
        target_printer_id=24,
        printer_manager=SimpleNamespace(get_client=lambda _: client),
        base_dir=tmp_path,
    )
    monkeypatch.setattr(
        instance, "_resolve_cert_and_advertise", lambda: (tmp_path / "cert", tmp_path / "key", instance.bind_ip)
    )
    return SimpleNamespace(instance=instance, services=services, modes=modes, entered=entered, client=client)


def assert_stopped(startup):
    assert not startup.instance.get_status()["running"]
    assert not startup.instance._tasks
    assert startup.instance._mqtt_bridge is None
    assert all(service.closed and not service.ready.is_set() for service in startup.services)


@pytest.mark.asyncio
async def test_nozzle_configuration_is_passed_only_to_mqtt(startup):
    startup.instance.nozzle_diameter = "0.6"
    startup.instance.nozzle_flow = "high_flow"
    assert await startup.instance.start_server() is True
    try:
        mqtt = next(service for service in startup.services if service.name == "SimpleMQTTServer")
        assert mqtt.kwargs["nozzle_diameter"] == "0.6"
        assert mqtt.kwargs["nozzle_flow"] == "high_flow"
        assert mqtt.kwargs["has_target"] is True
        ftp = next(service for service in startup.services if service.name == "VirtualPrinterFTPServer")
        assert "nozzle_diameter" not in ftp.kwargs
    finally:
        await startup.instance.stop_server()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "mode"),
    [
        ("VirtualPrinterFTPServer", "exit"),
        ("SimpleMQTTServer", "raise"),
        ("BindServer", "ready_exit"),
        ("VirtualPrinterSSDPServer", "exit"),
    ],
)
async def test_failed_listener_cleans_up_without_attaching_bridge(startup, caplog, service, mode):
    startup.modes[service] = mode
    with caplog.at_level(logging.INFO):
        # An exited listener must fail immediately, not consume the 5 s timeout.
        assert await asyncio.wait_for(startup.instance.start_server(), timeout=1) is False
    assert_stopped(startup)
    startup.client.register_raw_message_handler.assert_not_called()
    # A listener that could not start is named, without a traceback.
    assert "[VP Startup VP] Not started on 192.0.2.10:" in caplog.text
    assert "could not start" in caplog.text
    assert startup.instance.ended_services()
    assert "services started" not in caplog.text

    # After the configuration is fixed, the same object can start cleanly.
    startup.modes.clear()
    assert await startup.instance.start_server() is True
    assert startup.instance.is_running
    startup.client.register_raw_message_handler.assert_called_once()
    await startup.instance.stop_server()
    startup.client.unregister_raw_message_handler.assert_called_once()
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_camera_worker_unavailable_does_not_block_other_vp_listeners(startup):
    assert await asyncio.wait_for(startup.instance.start_server(), timeout=7) is True
    assert startup.instance.is_running
    assert startup.instance._worker_camera_lease is None
    await startup.instance.stop_server()
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_worker_camera_runtime_refuses_direct_vp_camera_proxy(startup):
    """An unavailable worker never opens a direct camera listener in main."""

    assert await startup.instance.start_server() is True
    assert startup.instance._worker_camera_lease is None
    assert all(service.name != "TCPProxy" for service in startup.services)
    await startup.instance.stop_server()
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_worker_camera_runtime_owns_vp_raw_camera_proxy(startup, monkeypatch):
    from backend.app.services import camera_runtime

    class Supervisor:
        start_raw_proxy = AsyncMock(return_value="raw-lease")
        stop_raw_proxy = AsyncMock()

    supervisor = Supervisor()
    runtime = camera_runtime.WorkerCameraRuntime(supervisor)
    monkeypatch.setattr(camera_runtime, "get_camera_runtime", lambda: runtime)

    assert await startup.instance.start_server() is True
    supervisor.start_raw_proxy.assert_awaited_once()
    raw_proxy_kwargs = supervisor.start_raw_proxy.call_args.kwargs
    assert raw_proxy_kwargs["bind_address"] == "192.0.2.10"
    assert raw_proxy_kwargs["listen_port"] == 322
    assert raw_proxy_kwargs["target_host"] == "192.0.2.20"
    assert raw_proxy_kwargs["target_port"] == 322
    # The stable identity is not a credential or endpoint string.
    uuid.UUID(raw_proxy_kwargs["identity"])
    # A camera bridge (N37): the VP's certificate, the printer's code, and the codes it accepts.
    bridge = raw_proxy_kwargs["bridge"]
    assert bridge["protocol"] == "rtsp"
    assert bridge["cert_path"] == str(startup.instance.cert_path)
    assert bridge["key_path"] == str(startup.instance.key_path)
    assert bridge["printer_code"] == "pr1nterCode"
    assert bridge["codes"][:2] == [[startup.instance.access_code, None], ["pr1nterCode", None]]
    await startup.instance.stop_server()
    supervisor.stop_raw_proxy.assert_awaited_once_with("raw-lease")
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_the_camera_bridge_gets_its_codes_again_until_the_vp_stops(startup, monkeypatch):
    from backend.app.services import camera_runtime

    class Supervisor:
        start_raw_proxy = AsyncMock(return_value="raw-lease")
        stop_raw_proxy = AsyncMock()
        update_camera_codes = AsyncMock(return_value=True)

    supervisor = Supervisor()
    runtime = camera_runtime.WorkerCameraRuntime(supervisor)
    monkeypatch.setattr(camera_runtime, "get_camera_runtime", lambda: runtime)
    monkeypatch.setattr(vp_manager, "CAMERA_CODES_REFRESH_SECONDS", 0.01)

    assert await startup.instance.start_server() is True
    for _ in range(200):
        if supervisor.update_camera_codes.await_count >= 2:
            break
        await asyncio.sleep(0.01)
    assert supervisor.update_camera_codes.await_count >= 2
    args = supervisor.update_camera_codes.await_args
    assert args.args == ("raw-lease",)
    assert args.kwargs["printer_code"] == "pr1nterCode"
    assert ["pr1nterCode", None] in args.kwargs["codes"]

    await startup.instance.stop_server()
    assert startup.instance._camera_codes_task is None
    sent = supervisor.update_camera_codes.await_count
    await asyncio.sleep(0.05)
    assert supervisor.update_camera_codes.await_count == sent
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_no_camera_bridge_without_the_printers_code(startup, monkeypatch):
    from backend.app.services import camera_runtime

    class Supervisor:
        start_raw_proxy = AsyncMock(return_value="raw-lease")
        stop_raw_proxy = AsyncMock()

    supervisor = Supervisor()
    runtime = camera_runtime.WorkerCameraRuntime(supervisor)
    monkeypatch.setattr(camera_runtime, "get_camera_runtime", lambda: runtime)
    startup.client.access_code = None

    assert await startup.instance.start_server() is True
    supervisor.start_raw_proxy.assert_not_awaited()
    assert startup.instance._worker_camera_lease is None
    await startup.instance.stop_server()
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_cancelled_startup_releases_waiters_and_listeners(startup):
    startup.modes["TCPProxy"] = "stall"
    before = asyncio.all_tasks()
    task = asyncio.create_task(startup.instance.start_server())
    await startup.entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert_stopped(startup)
    assert not (asyncio.all_tasks() - before)


@pytest.mark.asyncio
async def test_service_creation_failure_releases_previously_created_tasks(startup, monkeypatch):
    monkeypatch.setattr(vp_manager, "BindServer", Mock(side_effect=RuntimeError("constructor failed")))
    assert await startup.instance.start_server() is False
    assert_stopped(startup)


@pytest.mark.asyncio
async def test_bridge_start_failure_detaches_registered_callback_and_refresh(startup, monkeypatch):
    original_start = MQTTBridge.start
    bridges = []

    async def fail_after_attach(bridge):
        await original_start(bridge)
        bridges.append(bridge)
        raise RuntimeError("failed after attachment")

    monkeypatch.setattr(MQTTBridge, "start", fail_after_attach)
    assert await startup.instance.start_server() is False
    assert_stopped(startup)
    startup.client.register_raw_message_handler.assert_called_once()
    startup.client.unregister_raw_message_handler.assert_called_once()
    assert bridges[0]._refresh_task is None


@pytest.mark.asyncio
async def test_tcp_proxy_readiness_tracks_real_local_listener(monkeypatch):
    # Loopback + OS-assigned port; no connection to a physical printer.
    proxy = TCPProxy("test", 0, "192.0.2.20", 322, bind_address="127.0.0.1")
    outgoing = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", outgoing)
    task = asyncio.create_task(proxy.start())
    try:
        await asyncio.wait_for(proxy.ready.wait(), timeout=EVENTUALLY)
        assert proxy._server.is_serving()
        outgoing.assert_not_called()
    finally:
        task.cancel()
        await task
    assert not proxy.ready.is_set()
    assert proxy._server is None


@pytest.mark.asyncio
async def test_tcp_proxy_occupied_port_does_not_report_ready():
    async with await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0) as occupied:
        port = occupied.sockets[0].getsockname()[1]
        proxy = TCPProxy("test", port, "192.0.2.20", 322, bind_address="127.0.0.1")
        await asyncio.wait_for(proxy.start(), timeout=EVENTUALLY)
        assert not proxy.ready.is_set()
        assert proxy._server is None
