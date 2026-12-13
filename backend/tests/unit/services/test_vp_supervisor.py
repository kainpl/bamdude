"""A VP whose services are down is restarted until they run (upstream Bambuddy #3687).

When a VP's bind address is not assigned yet as BamDude starts (a DHCP
interface still waiting for its lease), FTP, MQTT, Bind and SSDP cannot bind.
A failed start releases every service, and nothing tried again until the VP
was turned off and on. The supervisor decides under the manager's lock,
publishes its restart where a retirement joins it, and never starts a VP that
was retired meanwhile.
"""

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.services.virtual_printer import manager as vp_manager
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance, VirtualPrinterManager
from backend.tests.bounds import EVENTUALLY

# TEST-NET-1 (RFC 5737): never assigned to an interface here.
UNASSIGNED_IP = "192.0.2.10"


def _instance(
    tmp_path, *, mode: str = "file_manager", bind_ip: str = UNASSIGNED_IP, **kwargs
) -> VirtualPrinterInstance:
    return VirtualPrinterInstance(
        vp_id=7,
        name="VP-1",
        mode=mode,
        model="BL-P001",
        access_code="12345678",
        serial_suffix="391800007",
        bind_ip=bind_ip,
        base_dir=tmp_path,
        **kwargs,
    )


class _AddressState:
    """Whether the fake services' bind address is assigned yet."""

    assigned = False


def _fake_services(monkeypatch) -> _AddressState:
    """FTP, MQTT, Bind and SSDP that bind only once the address is assigned.

    Like the real ones: a bind failure is logged by the service, which then
    returns and so ends its task; a bound service sets ``ready`` and runs
    until it is stopped. Ending, FTP and MQTT close the VP's shared
    ``activities`` as the real servers' ``stop`` does.
    """
    state = _AddressState()

    class FakeService:
        def __init__(self, *args, **kwargs):
            self.ready = asyncio.Event()
            self._stopped = asyncio.Event()
            self.connections = SimpleNamespace(cuts=0)
            self.activities = kwargs.get("activities")

        async def start(self):
            try:
                if not state.assigned:
                    return
                self.ready.set()
                await self._stopped.wait()
            finally:
                await self.stop()

        async def stop(self):
            if self.activities is not None:
                self.activities.closing = True
            self.ready.clear()
            self._stopped.set()

        def close_admission(self):
            pass

        def set_bridge(self, bridge):
            pass

    for name in ("VirtualPrinterFTPServer", "SimpleMQTTServer", "BindServer", "VirtualPrinterSSDPServer"):
        monkeypatch.setattr(vp_manager, name, FakeService)
    return state


def _no_certs(monkeypatch, instance: VirtualPrinterInstance) -> None:
    monkeypatch.setattr(
        instance,
        "_resolve_cert_and_advertise",
        lambda: (Path("/tmp/cert.pem"), Path("/tmp/key.pem"), instance.bind_ip),  # nosec B108
    )


class TestStartServerReportsFailure:
    @pytest.mark.asyncio
    async def test_real_services_on_an_unassigned_address_are_not_started(self, tmp_path, caplog):
        """The reporter's case, with the real services and certificates."""
        instance = _instance(tmp_path)
        caplog.set_level(logging.INFO)
        loop = asyncio.get_running_loop()
        begun = loop.time()
        started = await instance.start_server()
        elapsed = loop.time() - begun

        assert started is False
        # Settled by the services ending, not by the 5 s readiness timeout.
        assert elapsed < 4.0
        assert "Server-mode services started" not in caplog.text
        assert "[VP VP-1] Not started on 192.0.2.10:" in caplog.text
        assert "could not start" in caplog.text
        # Released as a whole, and down by name until the next start.
        assert instance._tasks == []
        assert instance.ended_services()
        # Each service names the VP in its own error, so with several VPs the
        # log says which one failed.
        assert "[VP-1] FTP server error" in caplog.text or "[VP-1] FTP port" in caplog.text
        assert "[VP-1] MQTT server error" in caplog.text or "[VP-1] MQTT port" in caplog.text

    @pytest.mark.asyncio
    async def test_bound_services_are_started(self, tmp_path, monkeypatch, caplog):
        _fake_services(monkeypatch).assigned = True
        instance = _instance(tmp_path)
        _no_certs(monkeypatch, instance)
        caplog.set_level(logging.INFO)
        try:
            assert await instance.start_server() is True
            assert instance.ended_services() == []
        finally:
            await instance.stop_server()
        assert "[VP VP-1] Server-mode services started on 192.0.2.10" in caplog.text
        assert "Not started" not in caplog.text
        # An ordinary stop is not a VP that is down.
        assert instance.ended_services() == []

    @pytest.mark.asyncio
    async def test_a_service_that_ends_later_is_named(self, tmp_path, monkeypatch):
        """The ending service closed the shared admission; the VP's own stop did not run."""
        _fake_services(monkeypatch).assigned = True
        instance = _instance(tmp_path)
        _no_certs(monkeypatch, instance)
        try:
            assert await instance.start_server() is True
            await instance._mqtt.stop()
            await asyncio.sleep(0)
            assert instance.activities.closing is True
            assert instance.ended_services() == ["MQTT"]
        finally:
            await instance.stop_server()


class TestProxyStart:
    @pytest.mark.asyncio
    async def test_a_proxy_whose_listeners_all_ended_is_reported(self, tmp_path, monkeypatch):
        class EndedProxy:
            def __init__(self, **kwargs):
                self.cuts = {}
                self.camera_leases_released = 0

            async def start(self):
                return  # every listener failed to bind

            async def stop(self):
                pass

            def close_admission(self):
                pass

        class RunningSSDP:
            def __init__(self, **kwargs):
                self._stopped = asyncio.Event()

            async def start(self):
                await self._stopped.wait()

            async def stop(self):
                self._stopped.set()

        monkeypatch.setattr(vp_manager, "SlicerProxyManager", EndedProxy)
        monkeypatch.setattr(vp_manager, "VirtualPrinterSSDPServer", RunningSSDP)
        instance = _instance(tmp_path, mode="proxy", target_printer_ip="192.0.2.20")
        _no_certs(monkeypatch, instance)
        try:
            assert await instance.start_proxy() is True
            await asyncio.sleep(0.01)
            assert instance.ended_services() == ["Proxy"]
        finally:
            await instance.stop_proxy()
        assert instance.ended_services() == []

    @pytest.mark.asyncio
    async def test_a_proxy_that_cannot_start_is_released_and_down(self, tmp_path, monkeypatch, caplog):
        """A failure before its tasks ran (a certificate, say) no longer breaks the sync."""
        instance = _instance(tmp_path, mode="proxy", target_printer_ip="192.0.2.20")

        def broken():
            raise OSError("certificate directory not writable")

        monkeypatch.setattr(instance, "_resolve_cert_and_advertise", broken)
        assert await instance.start_proxy() is False
        assert instance._tasks == []
        assert instance.ended_services() == ["Proxy"]
        assert "[VP VP-1] Proxy mode failed to start" in caplog.text


class _FakeInstance:
    def __init__(self, vp_id: int, name: str, ended: list[str]):
        self.id = vp_id
        self.name = name
        self.ended = ended
        self.is_proxy = False
        self._config_pending = False
        self._down_services: list[str] = []
        self._stop_task = None
        self.activities = SimpleNamespace(closing=False)
        self.stop_server = AsyncMock()
        self.start_server = AsyncMock(return_value=True)
        # What a drain's outcome reads.
        self._proxy = None
        self.proxy_cuts = {}
        self.camera_leases_released = 0
        self.missing_options = 0

    @property
    def is_running(self) -> bool:
        return not self.ended

    def ended_services(self) -> list[str]:
        return list(self.ended)

    def close_admission(self):
        self.activities.closing = True


def _manager(tmp_path, monkeypatch) -> VirtualPrinterManager:
    monkeypatch.setattr(vp_manager.app_settings, "base_dir", tmp_path)
    return VirtualPrinterManager()


class TestSupervisorBackoff:
    @pytest.mark.asyncio
    async def test_restarts_at_once_then_backs_off_up_to_the_cap(self, tmp_path, monkeypatch, caplog):
        manager = _manager(tmp_path, monkeypatch)
        down = _FakeInstance(1, "VP-1", ["FTP", "MQTT"])
        manager._instances[1] = down
        caplog.set_level(logging.INFO)

        restarts_at = []
        for now in range(0, 1300, 5):
            before = down.start_server.await_count
            await manager._restart_ended(float(now))
            if down.start_server.await_count > before:
                restarts_at.append(now)

        gaps = [b - a for a, b in zip(restarts_at, restarts_at[1:], strict=False)]
        assert restarts_at[0] == 0
        assert gaps[:6] == [10, 20, 40, 80, 160, 300]
        assert set(gaps[6:]) == {300}
        # One line when it goes down, none per attempt.
        assert caplog.text.count("[VP VP-1] FTP, MQTT stopped, the VP is unreachable") == 1
        # The services found down are named before the stop.
        assert down._down_services == ["FTP", "MQTT"]

    @pytest.mark.asyncio
    async def test_waits_out_the_backoff(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        down = _FakeInstance(1, "VP-1", ["Bind"])
        manager._instances[1] = down
        await manager._restart_ended(100.0)
        await manager._restart_ended(109.0)
        assert down.start_server.await_count == 1
        await manager._restart_ended(110.0)
        assert down.start_server.await_count == 2

    @pytest.mark.asyncio
    async def test_recovery_is_logged_once_and_resets_the_backoff(self, tmp_path, monkeypatch, caplog):
        manager = _manager(tmp_path, monkeypatch)
        vp = _FakeInstance(1, "VP-1", ["SSDP"])
        manager._instances[1] = vp
        caplog.set_level(logging.INFO)
        await manager._restart_ended(0.0)
        await manager._restart_ended(10.0)
        vp.ended = []
        await manager._restart_ended(30.0)
        await manager._restart_ended(40.0)
        assert caplog.text.count("[VP VP-1] Running again") == 1
        assert 1 not in manager._restart_backoff

        # A later failure starts from the shortest delay again.
        vp.ended = ["SSDP"]
        await manager._restart_ended(50.0)
        assert vp.start_server.await_count == 3
        assert manager._restart_backoff[1] == (manager.RESTART_BACKOFF_MIN, 50.0 + manager.RESTART_BACKOFF_MIN)

    @pytest.mark.asyncio
    async def test_a_running_vp_is_left_alone(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        up = _FakeInstance(1, "VP-1", [])
        manager._instances[1] = up
        await manager._restart_ended(0.0)
        assert up.stop_server.await_count == 0
        assert up.start_server.await_count == 0

    @pytest.mark.asyncio
    async def test_a_removed_vp_is_not_restarted_and_forgets_its_backoff(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        down = _FakeInstance(1, "VP-1", ["FTP"])
        manager._instances[1] = down
        await manager._restart_ended(0.0)
        assert await manager.remove_instance(1) is True  # turned off, or deleted
        assert manager._restart_backoff == {}
        await manager._restart_ended(1000.0)
        assert down.start_server.await_count == 1

    @pytest.mark.asyncio
    async def test_a_failing_restart_does_not_stop_the_others(self, tmp_path, monkeypatch, caplog):
        manager = _manager(tmp_path, monkeypatch)
        broken = _FakeInstance(1, "VP-1", ["FTP"])
        broken.start_server.side_effect = RuntimeError("boom")
        other = _FakeInstance(2, "VP-2", ["MQTT"])
        manager._instances[1] = broken
        manager._instances[2] = other
        await manager._restart_ended(0.0)
        assert other.start_server.await_count == 1
        assert "[VP VP-1] Restart failed" in caplog.text

    @pytest.mark.asyncio
    async def test_a_vp_retired_while_it_stopped_is_not_started(self, tmp_path, monkeypatch):
        """A sync, a deletion or a drain may take the VP between its stop and its start."""
        manager = _manager(tmp_path, monkeypatch)
        down = _FakeInstance(1, "VP-1", ["FTP"])
        manager._instances[1] = down

        async def retired_meanwhile():
            manager._instances.pop(1)

        down.stop_server.side_effect = retired_meanwhile
        await manager._restart_ended(0.0)
        assert down.stop_server.await_count == 1
        assert down.start_server.await_count == 0

    @pytest.mark.asyncio
    async def test_a_vp_its_owner_holds_is_left_to_it(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        pending = _FakeInstance(1, "VP-1", ["FTP"])
        pending._config_pending = True  # a sync is about to change it
        deleting = _FakeInstance(2, "VP-2", ["FTP"])
        starting = _FakeInstance(3, "VP-3", ["FTP"])
        manager._instances.update({1: pending, 2: deleting, 3: starting})
        manager.begin_delete(2)
        gate = asyncio.Event()
        manager._starts[3] = asyncio.create_task(gate.wait())
        try:
            await manager._restart_ended(0.0)
            for vp in (pending, deleting, starting):
                assert vp.start_server.await_count == 0
        finally:
            gate.set()
            await manager._starts[3]

    @pytest.mark.asyncio
    async def test_nothing_is_restarted_while_a_sync_runs(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        down = _FakeInstance(1, "VP-1", ["FTP"])
        manager._instances[1] = down
        gate = asyncio.Event()
        manager._sync_task = asyncio.create_task(gate.wait())
        try:
            await manager._restart_ended(0.0)
            assert down.start_server.await_count == 0
        finally:
            gate.set()
            await manager._sync_task
        await manager._restart_ended(1.0)
        assert down.start_server.await_count == 1


class TestRecoveryEndToEnd:
    @pytest.mark.asyncio
    async def test_the_vp_comes_up_once_its_address_is_assigned(self, tmp_path, monkeypatch, caplog):
        address = _fake_services(monkeypatch)
        manager = _manager(tmp_path, monkeypatch)
        instance = _instance(tmp_path)
        _no_certs(monkeypatch, instance)
        manager._instances[instance.id] = instance
        caplog.set_level(logging.INFO)
        try:
            assert await instance.start_server() is False
            assert instance.ended_services() == ["FTP", "MQTT", "Bind", "SSDP"]
            await manager._restart_ended(0.0)  # still no address
            assert instance.ended_services() == ["FTP", "MQTT", "Bind", "SSDP"]
            assert instance.is_running is False

            address.assigned = True  # the DHCP lease arrives
            await manager._restart_ended(10.0)
            assert instance.ended_services() == []
            assert instance.is_running is True
            await manager._restart_ended(20.0)
        finally:
            await instance.stop_server()
        assert caplog.text.count("[VP VP-1] Running again") == 1
        assert "[VP VP-1] Server-mode services started on 192.0.2.10" in caplog.text

    @pytest.mark.asyncio
    async def test_a_service_that_ended_later_brings_the_vp_back(self, tmp_path, monkeypatch, caplog):
        _fake_services(monkeypatch).assigned = True
        manager = _manager(tmp_path, monkeypatch)
        instance = _instance(tmp_path)
        _no_certs(monkeypatch, instance)
        manager._instances[instance.id] = instance
        caplog.set_level(logging.INFO)
        try:
            assert await instance.start_server() is True
            first_ftp = instance._ftp
            await instance._ftp.stop()  # its server ended; the VP refuses work since
            await asyncio.sleep(0)
            await manager._restart_ended(0.0)
            assert instance.ended_services() == []
            assert instance.is_running is True
            assert instance.activities.closing is False
            assert instance._ftp is not first_ftp
            await manager._restart_ended(10.0)
        finally:
            await instance.stop_server()
        assert "[VP VP-1] FTP stopped, the VP is unreachable" in caplog.text
        assert caplog.text.count("[VP VP-1] Running again") == 1


class TestSupervisorLifecycle:
    @pytest.mark.asyncio
    async def test_one_supervisor_and_it_stops_with_the_rest(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        monkeypatch.setattr(manager, "SUPERVISE_INTERVAL", 0.01)
        checked = asyncio.Event()

        async def check(now):
            checked.set()

        monkeypatch.setattr(manager, "_restart_ended", check)
        manager.start_supervisor()
        task = manager._supervisor_task
        manager.start_supervisor()  # a second call does not start a second loop
        assert manager._supervisor_task is task
        await asyncio.wait_for(checked.wait(), timeout=EVENTUALLY)

        await manager.stop_all()
        assert task.done()
        assert manager._supervisor_task is None
        # Admission stays closed after a drain: no supervisor comes back.
        manager.start_supervisor()
        assert manager._supervisor_task is None

    @pytest.mark.asyncio
    async def test_a_failing_check_keeps_the_supervisor_running(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path, monkeypatch)
        monkeypatch.setattr(manager, "SUPERVISE_INTERVAL", 0.01)
        calls = 0

        async def check(now):
            nonlocal calls
            calls += 1
            raise RuntimeError("boom")

        monkeypatch.setattr(manager, "_restart_ended", check)
        manager.start_supervisor()
        for _ in range(100):
            if calls >= 2:
                break
            await asyncio.sleep(0.01)
        assert calls >= 2
        await manager.stop_all()

    @pytest.mark.asyncio
    async def test_a_drain_joins_a_restart_in_flight(self, tmp_path, monkeypatch):
        """The restart is in ``_starts``: the retirement waits for it, the drain does not cut it."""
        manager = _manager(tmp_path, monkeypatch)
        down = _FakeInstance(1, "VP-1", ["FTP"])
        manager._instances[1] = down
        release = asyncio.Event()
        starting = asyncio.Event()

        async def slow_start():
            starting.set()
            await release.wait()
            return True

        down.start_server.side_effect = slow_start
        check = asyncio.create_task(manager._restart_ended(0.0))
        await asyncio.wait_for(starting.wait(), timeout=EVENTUALLY)
        restart = manager._starts[1]

        drain = asyncio.create_task(manager.stop_all())
        await asyncio.sleep(0.05)
        assert not drain.done()
        assert not restart.done()

        release.set()
        await asyncio.wait_for(drain, timeout=EVENTUALLY)
        assert restart.done() and not restart.cancelled()
        assert manager._instances == {}
        assert 1 not in manager._starts
        await asyncio.gather(check, return_exceptions=True)
