"""The library file service's refusal, the reasons the Information page shows, and the two log lines.

Narrow spec «library file service unavailable», step 1 (vault 60-specs). The refusal is typed only when the
service cannot take work; a request the monitor interrupted while the broker still serves is the file's own
failure. A close we made ourselves writes no state and no line. These tests use fakes; the real broker's death
is exercised in ``integration/test_library_service_unavailable.py``.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from embedded_nats import RecoveryRequired

from backend.app.services import library_file_runtime as lfr, local_worker_broker as lwb
from backend.app.services.library_file_runtime import (
    UNAVAILABLE,
    LibraryFileRuntime,
    LibraryFileServiceUnavailable,
    ensure_library_file_service_ready,
)

TOKEN = "sentinel-token-never-logged"
LOST_SERVICE = "lost the local worker broker"
LOST_BROKER = "Local worker broker lost"


class FakeProcess:
    pid = 4242

    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class FakeWorker:
    def __init__(self, code=None, stop_fails=False):
        self.process = FakeProcess(code)
        self.stop_fails = stop_fails

    def stop(self):
        if self.stop_fails:
            raise RuntimeError("the end of the worker could not be proven")

    def rss(self):
        return 0


class FakeConnection:
    def __init__(self, connected=True):
        self.is_connected = connected

    async def close(self):
        self.is_connected = False


class FakeStore:
    async def delete(self, name):
        return None


def serving(tmp_path, *, worker=None) -> LibraryFileRuntime:
    """A runtime as a finished start leaves it, on fakes: ready, connected, one worker."""
    runtime = LibraryFileRuntime(tmp_path, SimpleNamespace(url="nats://127.0.0.1:1", token=TOKEN))
    runtime.nc = FakeConnection()
    runtime.store = FakeStore()
    runtime.worker = worker or FakeWorker()
    runtime.ready, runtime.reason = True, None
    return runtime


SOURCE = {"path": "model.3mf", "root": "."}


@pytest.mark.parametrize("state", ["not_ready", "closed", "worker_ended"])
async def test_admission_refusals_are_the_typed_refusal_with_the_same_sentence(tmp_path, state):
    runtime = serving(tmp_path)
    if state == "not_ready":
        runtime.ready = False
    elif state == "closed":
        runtime.closed = True
    else:
        runtime.worker = FakeWorker(code=1)  # the check inside the slot: the worker process already ended
    with pytest.raises(LibraryFileServiceUnavailable) as refused:
        await runtime.request("hash", SOURCE)
    assert str(refused.value) == UNAVAILABLE


async def _interrupt(runtime, how) -> BaseException:
    entered = asyncio.Event()

    async def hang(command, timeout):
        entered.set()
        await asyncio.Event().wait()

    runtime.rpc = hang
    request = asyncio.create_task(runtime.request("hash", SOURCE))
    await entered.wait()
    await how(runtime)
    with pytest.raises(BaseException) as raised:
        await request
    return raised.value


async def monitor_interrupt(runtime):
    """What ``watch`` does on a worker that died or outgrew its budget."""
    runtime.interrupted_task = runtime.active_task
    runtime.active_task.cancel()


async def broker_lost(runtime):
    runtime.nc.is_connected = False  # nats-py marks the connection closed first, then runs the callback
    await runtime.disconnected()


async def test_a_monitor_interrupt_with_the_broker_serving_is_the_files_own_failure(tmp_path):
    error = await _interrupt(serving(tmp_path), monitor_interrupt)
    assert type(error) is RuntimeError
    assert str(error) == UNAVAILABLE


async def test_an_interrupt_by_a_lost_broker_is_the_services_refusal_and_one_line(tmp_path, caplog):
    runtime = serving(tmp_path)
    with caplog.at_level(logging.WARNING, logger=lfr.__name__):
        error = await _interrupt(runtime, broker_lost)
    assert isinstance(error, LibraryFileServiceUnavailable)
    assert runtime.health() == {"state": "unavailable", "reason": "broker_disconnected"}
    assert [r.levelno for r in caplog.records if LOST_SERVICE in r.getMessage()] == [logging.WARNING]
    assert TOKEN not in caplog.text


async def test_our_own_close_writes_no_state_and_no_line(tmp_path, caplog):
    runtime = serving(tmp_path)
    runtime.closed, runtime.ready, runtime.reason = True, False, "startup_failed"
    with caplog.at_level(logging.WARNING, logger=lfr.__name__):
        await runtime.disconnected()
    assert runtime.reason == "startup_failed"
    assert LOST_SERVICE not in caplog.text


async def test_a_stop_marks_itself_closed_before_its_connection_closes(tmp_path, caplog):
    runtime = serving(tmp_path)
    seen = []

    class Watching(FakeConnection):
        async def close(self):
            seen.append(runtime.closed)
            await runtime.disconnected()  # what nats-py does on our own close

    runtime.nc = Watching()
    with caplog.at_level(logging.WARNING, logger=lfr.__name__):
        await runtime.stop()
    assert seen == [True]
    assert runtime.reason is None
    assert LOST_SERVICE not in caplog.text


async def test_a_failed_start_keeps_startup_failed_through_its_own_cleanup(tmp_path, monkeypatch):
    """The failed start's cleanup closes the connection; its callback must not overwrite the reason (r1 M2)."""
    runtime = LibraryFileRuntime(tmp_path, SimpleNamespace(url="nats://127.0.0.1:1", token=TOKEN))

    class Js:
        async def streams_info(self):
            return []

        async def create_object_store(self, **kwargs):
            return FakeStore()

    class Connection(FakeConnection):
        def jetstream(self, timeout):
            return Js()

        async def close(self):
            self.is_connected = False
            await runtime.disconnected()

    async def connect(*args, **kwargs):
        return Connection()

    async def broken_launch():
        raise RuntimeError("library file worker exited")

    import nats

    monkeypatch.setattr(nats, "connect", connect)
    monkeypatch.setattr(runtime, "launch", broken_launch)
    with pytest.raises(RuntimeError, match="worker exited"):
        await runtime.start()
    assert runtime.closed
    assert runtime.health() == {"state": "unavailable", "reason": "startup_failed"}


async def test_an_unproven_retire_stays_ownership_uncertain(tmp_path):
    runtime = serving(tmp_path, worker=FakeWorker(code=1, stop_fails=True))
    runtime.monitor = asyncio.create_task(runtime.watch())
    try:
        for _ in range(100):
            if runtime.uncertain:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.05)
    finally:
        runtime.closed = True
        runtime.monitor.cancel()
        await asyncio.gather(runtime.monitor, return_exceptions=True)
    assert runtime.uncertain
    assert runtime.reason == "ownership_uncertain"  # never «worker_restarting»: no restart follows it


def test_the_readiness_check_reads_only_the_module_runtimes_flags(monkeypatch):
    class NoProbes:
        def __init__(self, ready, closed):
            self.ready, self.closed = ready, closed

        def health(self):
            raise AssertionError("the check must not ask health()")

    monkeypatch.setattr(lfr, "get_library_file_runtime", lambda: pytest.fail("the check must not ask the getter"))
    for current in (None, NoProbes(False, False), NoProbes(True, True)):
        monkeypatch.setattr(lfr, "runtime", current)
        with pytest.raises(LibraryFileServiceUnavailable):
            ensure_library_file_service_ready()
    monkeypatch.setattr(lfr, "runtime", NoProbes(True, False))
    ensure_library_file_service_ready()


async def test_a_start_without_the_broker_says_broker_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(lfr, "runtime", None)
    monkeypatch.setattr(lfr, "get_local_worker_broker", lambda: None)
    assert lfr.get_library_file_health() == {"state": "unavailable", "reason": "not_started"}
    with pytest.raises(RuntimeError):
        await lfr.start_library_file_runtime(tmp_path)
    assert lfr.get_library_file_health() == {"state": "unavailable", "reason": "broker_unavailable"}


def test_the_broker_row_is_a_snapshot_of_what_the_module_holds(monkeypatch):
    monkeypatch.setattr(lwb, "_owner", None)
    assert lwb.get_local_worker_broker_health() == {"state": "unavailable", "reason": "not_started"}
    for failure in ("startup_failed", "recovery_required"):
        monkeypatch.setattr(lwb, "_start_failure", failure)
        assert lwb.get_local_worker_broker_health() == {"state": "unavailable", "reason": failure}
    owner = SimpleNamespace(nc=FakeConnection(), server=None)  # no server: nothing is probed
    monkeypatch.setattr(lwb, "_owner", owner)
    assert lwb.get_local_worker_broker_health() == {"state": "ready", "reason": None}
    owner.nc.is_connected = False
    assert lwb.get_local_worker_broker_health() == {"state": "unavailable", "reason": "disconnected"}
    owner.nc = None
    assert lwb.get_local_worker_broker_health() == {"state": "unavailable", "reason": "disconnected"}


@pytest.mark.parametrize(
    ("raised", "remembered"),
    [(RecoveryRequired("refused", reason="lease_held"), "recovery_required"), (TimeoutError(), "startup_failed")],
)
async def test_the_broker_remembers_why_its_start_failed(tmp_path, monkeypatch, raised, remembered):
    monkeypatch.setattr(lwb, "_owner", None)

    async def failing(self):
        raise raised

    monkeypatch.setattr(lwb.LocalWorkerBroker, "start", failing)
    with pytest.raises(type(raised)):
        await lwb.start_local_worker_broker(tmp_path)
    assert lwb.get_local_worker_broker_health() == {"state": "unavailable", "reason": remembered}

    async def starting(self):
        self.nc = FakeConnection()

    monkeypatch.setattr(lwb.LocalWorkerBroker, "start", starting)
    await lwb.start_local_worker_broker(tmp_path)
    assert lwb.get_local_worker_broker_health() == {"state": "ready", "reason": None}


class FakeServer:
    """What the lost-broker line reads of ``NatsServer``: pid, returncode, log_path."""

    pid = 777
    log_path = Path("store") / "logs" / "nats.log"

    def __init__(self, codes, on_read=None):
        self.codes = list(codes)
        self.on_read = on_read

    @property
    def returncode(self):
        if self.on_read:
            self.on_read()
        return self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]


def broker_with(server) -> lwb.LocalWorkerBroker:
    owner = lwb.LocalWorkerBroker(Path("unused"))
    owner.token = TOKEN
    owner.server = server
    return owner


def lost_lines(caplog):
    return [r for r in caplog.records if LOST_BROKER in r.getMessage()]


@pytest.mark.parametrize(
    ("codes", "says"),
    [([None, None, 3], "exited with code 3"), ([None], "is still running"), ([-9], "exited with code -9")],
)
async def test_a_lost_broker_is_one_line_with_its_pid_its_end_and_its_log(caplog, monkeypatch, codes, says):
    monkeypatch.setattr(lwb, "_EXIT_WAIT_SECONDS", 0.2)
    owner = broker_with(FakeServer(codes))
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await owner._closed()
    [line] = lost_lines(caplog)
    message = line.getMessage()
    assert "pid=777" in message and says in message
    assert str(Path("store") / "logs" / "nats.log") in message
    assert TOKEN not in caplog.text


async def test_a_stop_during_the_wait_is_never_still_running(caplog, monkeypatch):
    monkeypatch.setattr(lwb, "_EXIT_WAIT_SECONDS", 0.2)
    owner = broker_with(None)
    owner.server = FakeServer([None], on_read=lambda: setattr(owner, "stopping", True))
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await owner._closed()
    [line] = lost_lines(caplog)
    assert "is still running" not in line.getMessage()
    assert "not read before BamDude stopped it" in line.getMessage()


async def test_a_status_that_cannot_be_read_never_raises(caplog):
    class Old(FakeServer):
        @property
        def returncode(self):
            raise AttributeError("an embedded-nats without returncode")

    owner = broker_with(Old([None]))
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await owner._closed()
    assert "could not be read" in lost_lines(caplog)[0].getMessage()


async def test_our_own_stop_writes_no_lost_broker_line(caplog):
    owner = broker_with(FakeServer([0]))
    owner.stopping = True
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await owner._closed()
    assert lost_lines(caplog) == []


async def test_a_stop_is_marked_before_it_closes_its_connection(caplog):
    """nats-py runs the close callback on our own close too. The stop - and so the cleanup of a failed start, which
    is a stop - marks itself first, or its own close would be logged as a lost broker."""

    class Stoppable(FakeServer):
        def stop(self):
            return None

    class Calling(FakeConnection):
        def __init__(self, closed_cb):
            super().__init__()
            self.closed_cb = closed_cb

        async def close(self):
            await super().close()
            await self.closed_cb()

    owner = broker_with(Stoppable([0]))
    owner.nc = Calling(owner._closed)
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await owner.stop()
    assert lost_lines(caplog) == []
    assert owner.server is None and owner.nc is None


class FakeContainment:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


async def test_stopping_a_broker_that_already_died_lets_shutdown_go_on(caplog):
    """r2 N1: ``NatsServer.stop()`` refuses a dead child with ``child_exited``; the rest of shutdown must run."""

    class Dead:
        def stop(self):
            raise RecoveryRequired("Managed NATS needs manual recovery", reason="child_exited")

    owner = broker_with(Dead())
    owner.nc = FakeConnection(connected=False)
    owner.containment = containment = FakeContainment()
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await owner.stop()
    assert owner.server is None and owner.nc is None and owner.containment is None
    assert containment.closed
    assert "already exited at stop" in caplog.text


async def test_any_other_stop_refusal_still_raises():
    class Refusing:
        def stop(self):
            raise RecoveryRequired("Managed NATS needs manual recovery", reason="marker_changed")

    owner = broker_with(Refusing())
    owner.containment = containment = FakeContainment()
    with pytest.raises(RecoveryRequired) as refused:
        await owner.stop()
    assert refused.value.reason == "marker_changed"
    assert owner.server is None and containment.closed
