"""MQTT sessions that stop reconnecting get rebuilt (upstream #2732).

A printer lost its session at 02:19 and did not return until 11:24 — nine hours
offline with the UI open. ``check_staleness()`` opens with
``if self.state.connected and self.is_stale()``, so it only handles the
half-broken session that is *still connected but quiet*; a client with
``connected=False`` returns immediately and paho's retry is the only thing left
watching. Ours has the same first line and is not even on a timer — it is called
from ``get_status()``, so a printer nobody is looking at has nothing watching it.

Four conditions, and **the fourth is what makes the sweep safe to run**: the MQTT
port must still answer. Without it, a farm powered down overnight would churn
clients and spam the log once a minute for every machine.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services import connection_watchdog as cw


def _printer(pid: int = 1, ip: str = "192.168.1.50"):
    return SimpleNamespace(id=pid, name=f"printer-{pid}", ip_address=ip)


def _client(*, connected: bool, silent_for: float | None):
    """``silent_for=None`` means the client never heard anything at all."""
    import time

    last = 0 if silent_for is None else time.time() - silent_for
    return SimpleNamespace(
        state=SimpleNamespace(connected=connected),
        _last_message_time=last,
        _last_connect_error=None,
    )


@pytest.fixture(autouse=True)
def _clear_cooldowns():
    cw._last_rebuild.clear()
    cw._port_closed_noted.clear()
    yield
    cw._last_rebuild.clear()
    cw._port_closed_noted.clear()


@pytest.mark.asyncio
class TestTheFourConditions:
    async def test_rebuilds_a_dead_session_whose_port_still_answers(self) -> None:
        """The reported case."""
        with patch.object(cw, "check_port", AsyncMock(return_value=True)):
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=600)) is True

    async def test_leaves_a_connected_client_alone(self) -> None:
        with patch.object(cw, "check_port", AsyncMock(return_value=True)) as probe:
            assert await cw.should_rebuild(_printer(), _client(connected=True, silent_for=600)) is False
        probe.assert_not_awaited(), "a connected client should not even cost a probe"

    async def test_leaves_a_client_with_no_message_or_attempt_timestamp_alone(self) -> None:
        """No recorded attempt means no age from which to decide recovery."""
        with patch.object(cw, "check_port", AsyncMock(return_value=True)):
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=None)) is False

    async def test_leaves_a_session_inside_the_grace_period_alone(self) -> None:
        """The grace sits past the 60s staleness timeout and the 30s max
        reconnect backoff, so a session recovering by itself is not cut short."""
        with patch.object(cw, "check_port", AsyncMock(return_value=True)):
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=120)) is False

    async def test_leaves_a_switched_off_printer_to_paho(self) -> None:
        """The condition that keeps this from becoming a nuisance: a farm
        powered down overnight must cause no client churn and no log spam."""
        with patch.object(cw, "check_port", AsyncMock(return_value=False)):
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=600)) is False

    async def test_a_printer_with_no_ip_is_skipped_without_probing(self) -> None:
        with patch.object(cw, "check_port", AsyncMock(return_value=True)) as probe:
            assert await cw.should_rebuild(_printer(ip=""), _client(connected=False, silent_for=600)) is False
        probe.assert_not_awaited()

    async def test_no_client_at_all_is_not_a_rebuild(self) -> None:
        assert await cw.should_rebuild(_printer(), None) is False

    async def test_the_port_probe_is_the_last_check(self) -> None:
        """It is the only condition that costs a network round trip, so the free
        ones must rule the printer out first."""
        with patch.object(cw, "check_port", AsyncMock(return_value=True)) as probe:
            await cw.should_rebuild(_printer(), _client(connected=False, silent_for=10))
        probe.assert_not_awaited()


@pytest.mark.asyncio
class TestRateLimiting:
    async def test_a_second_rebuild_is_suppressed_within_the_cooldown(self) -> None:
        """A printer whose session dies immediately must not be rebuilt every
        sweep."""
        import time

        cw._last_rebuild[1] = time.time()
        with patch.object(cw, "check_port", AsyncMock(return_value=True)):
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=600)) is False

    async def test_the_cooldown_expires(self) -> None:
        import time

        cw._last_rebuild[1] = time.time() - (cw.REBUILD_COOLDOWN_SECONDS + 1)
        with patch.object(cw, "check_port", AsyncMock(return_value=True)):
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=600)) is True


@pytest.mark.asyncio
class TestTheSweep:
    async def _run(self, printers, clients, *, port_open=True, connect_ok=True):
        with (
            patch.object(cw, "check_port", AsyncMock(return_value=port_open)),
            patch.object(cw.printer_manager, "get_client", side_effect=lambda pid: clients.get(pid)),
            patch.object(cw.printer_manager, "connect_printer", AsyncMock(return_value=connect_ok)) as connect,
            patch.object(cw, "async_session") as session,
        ):
            ctx = session.return_value
            ctx.__aenter__ = AsyncMock(return_value=_db_with(printers))
            ctx.__aexit__ = AsyncMock(return_value=False)
            count = await cw.sweep_once()
        return count, connect

    async def test_a_dead_session_is_rebuilt(self) -> None:
        printers = [_printer(1)]
        clients = {1: _client(connected=False, silent_for=600)}
        count, connect = await self._run(printers, clients)

        assert count == 1
        connect.assert_awaited_once()

    async def test_one_bad_client_does_not_end_the_sweep(self) -> None:
        """A farm must not lose its watchdog because one printer threw."""

        class _Explodes:
            @property
            def state(self):
                raise RuntimeError("boom")

        printers = [_printer(1), _printer(2)]
        clients = {1: _Explodes(), 2: _client(connected=False, silent_for=600)}
        count, connect = await self._run(printers, clients)

        assert count == 1, "the second printer must still be rebuilt"
        connect.assert_awaited_once()

    async def test_a_printer_that_came_back_clears_its_cooldown(self) -> None:
        """So its next failure is judged on its own merits rather than being
        suppressed by an old one."""
        cw._last_rebuild[1] = 12345.0
        printers = [_printer(1)]
        clients = {1: _client(connected=True, silent_for=1)}

        await self._run(printers, clients)

        assert 1 not in cw._last_rebuild

    async def test_a_failed_rebuild_is_not_counted(self) -> None:
        printers = [_printer(1)]
        clients = {1: _client(connected=False, silent_for=600)}
        count, _ = await self._run(printers, clients, connect_ok=False)
        assert count == 0


def _db_with(printers):
    from unittest.mock import MagicMock

    db = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = printers
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.parametrize(
    "started,connected,port,cooldown,expected",
    [
        (0.0, False, True, False, True),
        (900.0, False, True, False, False),
        (0.0, True, True, False, False),
        (0.0, False, False, False, False),
        (0.0, False, True, True, False),
        (None, False, True, False, False),
    ],
)
async def test_never_message_recovery_retains_grace_port_and_cooldown(
    monkeypatch, started, connected, port, cooldown, expected
):
    monkeypatch.setattr(cw.time, "time", lambda: 1000.0)
    client = _client(connected=connected, silent_for=None)
    client._connect_started_at = started
    if cooldown:
        cw._last_rebuild[1] = 999.0
    with patch.object(cw, "check_port", AsyncMock(return_value=port)) as probe:
        assert await cw.should_rebuild(_printer(), client) is expected
    if connected or cooldown or started is None or started == 900.0:
        probe.assert_not_awaited()


def test_connect_records_new_attempt_without_faking_message_or_carrying_old_age(monkeypatch):
    from backend.app.services import bambu_mqtt

    old = bambu_mqtt.BambuMQTTClient("192.0.2.1", "OLD", "fake")
    old._connect_started_at = 12.0
    fresh = bambu_mqtt.BambuMQTTClient("192.0.2.1", "FRESH", "fake")
    fresh.carry_print_lifecycle_from(old)
    assert fresh._connect_started_at is None
    with patch.object(bambu_mqtt.mqtt, "Client"), patch.object(bambu_mqtt.time, "time", return_value=500.0):
        fresh.connect()
    assert fresh._connect_started_at == 500.0
    assert fresh._last_message_time == 0


@pytest.mark.parametrize("message,attempt,expected", [(600.0, 990.0, True), (990.0, 600.0, False)])
async def test_last_message_age_takes_priority_over_connect_attempt(monkeypatch, message, attempt, expected):
    monkeypatch.setattr(cw.time, "time", lambda: 1000.0)
    client = _client(connected=False, silent_for=None)
    client._last_message_time = message
    client._connect_started_at = attempt
    with patch.object(cw, "check_port", AsyncMock(return_value=True)) as probe:
        assert await cw.should_rebuild(_printer(), client) is expected
    if expected:
        probe.assert_awaited_once()
    else:
        probe.assert_not_awaited()


# -- upstream #3946: a stopped network thread, the once-per-outage note, a stray cancel --------


def _paho_stopped(client):
    client.network_thread_alive = lambda: False
    return client


@pytest.mark.asyncio
class TestAStoppedNetworkThread:
    """paho's network thread is what retries; once it has ended nothing reconnects the client."""

    async def test_is_rebuilt_while_the_port_is_silent_and_without_a_probe(self) -> None:
        client = _paho_stopped(_client(connected=False, silent_for=600))
        with patch.object(cw, "check_port", AsyncMock(return_value=False)) as probe:
            assert await cw.should_rebuild(_printer(), client) is True
        probe.assert_not_awaited()

    async def test_still_waits_out_the_grace_and_the_cooldown(self) -> None:
        import time

        with patch.object(cw, "check_port", AsyncMock(return_value=False)):
            young = _paho_stopped(_client(connected=False, silent_for=120))
            assert await cw.should_rebuild(_printer(), young) is False
            cw._last_rebuild[1] = time.time()
            old = _paho_stopped(_client(connected=False, silent_for=600))
            assert await cw.should_rebuild(_printer(), old) is False

    async def test_a_client_that_cannot_say_is_taken_as_retrying(self) -> None:
        """The old rule for a client without ``network_thread_alive``: the port decides."""
        with patch.object(cw, "check_port", AsyncMock(return_value=False)) as probe:
            assert await cw.should_rebuild(_printer(), _client(connected=False, silent_for=600)) is False
        probe.assert_awaited_once()


@pytest.mark.asyncio
class TestAClosedPortIsSaidOncePerOutage:
    async def test_said_once_however_many_sweeps(self, caplog) -> None:
        caplog.set_level("INFO", logger=cw.__name__)
        client = _client(connected=False, silent_for=600)
        with patch.object(cw, "check_port", AsyncMock(return_value=False)):
            for _ in range(3):
                assert await cw.should_rebuild(_printer(), client) is False
        notes = [r for r in caplog.records if "leaving the reconnect to paho" in r.getMessage()]
        assert len(notes) == 1
        assert notes[0].levelname == "INFO"
        assert 1 in cw._port_closed_noted

    async def test_a_reconnect_ends_the_outage(self) -> None:
        cw._port_closed_noted.add(1)
        await TestTheSweep()._run([_printer(1)], {1: _client(connected=True, silent_for=1)})
        assert 1 not in cw._port_closed_noted

    async def test_a_rebuild_ends_the_outage(self) -> None:
        cw._port_closed_noted.add(1)
        count, _ = await TestTheSweep()._run([_printer(1)], {1: _client(connected=False, silent_for=600)})
        assert count == 1
        assert 1 not in cw._port_closed_noted

    async def test_the_sweep_says_why_a_stopped_thread_is_rebuilt(self, caplog) -> None:
        caplog.set_level("WARNING", logger=cw.__name__)
        client = _paho_stopped(_client(connected=False, silent_for=600))
        client._last_connect_error = "ConnectionRefusedError: [Errno 111] refused"
        count, _ = await TestTheSweep()._run([_printer(1)], {1: client}, port_open=False)
        assert count == 1
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "network thread has stopped" in text
        assert "ConnectionRefusedError" in text

    async def test_stopping_the_watchdog_forgets_the_notes(self) -> None:
        cw._port_closed_noted.add(7)
        await cw.stop_connection_watchdog()
        assert not cw._port_closed_noted


@pytest.mark.asyncio
class TestOnlyItsOwnCancelEndsTheLoop:
    async def test_a_stray_cancel_inside_a_sweep_does_not_end_it(self, monkeypatch) -> None:
        sweeps = 0
        survived = asyncio.Event()

        async def _sweep():
            nonlocal sweeps
            sweeps += 1
            if sweeps == 1:
                raise asyncio.CancelledError  # raised by something awaited inside, not by a cancel of the task
            survived.set()
            return 0

        monkeypatch.setattr(cw, "SWEEP_INTERVAL_SECONDS", 0)
        monkeypatch.setattr(cw, "sweep_once", _sweep)
        task = asyncio.create_task(cw._run())
        try:
            await asyncio.wait_for(survived.wait(), timeout=5)
            assert not task.done()
        finally:
            task.cancel()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5)
        assert task.done()
        assert sweeps >= 2

    async def test_its_own_cancel_ends_it(self, monkeypatch) -> None:
        monkeypatch.setattr(cw, "SWEEP_INTERVAL_SECONDS", 3600)
        task = asyncio.create_task(cw._run())
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5)
        assert task.done()
