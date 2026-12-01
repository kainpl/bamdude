"""Dead SMB calls cannot freeze the loop, fill its executor or publish late."""

import asyncio
import logging
import time
from pathlib import Path
from threading import Event

import pytest

from backend.app.services import source_io
from backend.app.services.filament_requirements import PrintRequirementsCache, SourceIdentity


@pytest.fixture(autouse=True)
def _no_timing_out_history():
    source_io._timing_out.clear()
    yield
    source_io._timing_out.clear()


@pytest.mark.asyncio
async def test_stalled_probe_is_bounded_reused_and_does_not_block_healthy_work(monkeypatch):
    monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 0.2)
    release = Event()
    calls = []

    def stalled():
        calls.append(1)
        release.wait(10)
        return "late result"

    try:
        task = asyncio.create_task(source_io.source_probe(("stall",), stalled))
        await asyncio.sleep(0.01)
        assert not task.done()
        assert await asyncio.to_thread(lambda: "shared executor alive") == "shared executor alive"
        with pytest.raises(source_io.SourceUnavailable, match="source_slow"):
            await task
        for _ in range(20):
            with pytest.raises(source_io.SourceUnavailable, match="source_slow"):
                await source_io.source_probe(("stall",), stalled)
        assert calls == [1]
        monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 5)
        assert await source_io.source_probe(("healthy",), lambda: 42) == 42
    finally:
        release.set()
        while ("stall",) in source_io._running:
            await asyncio.sleep(0.001)


@pytest.mark.asyncio
async def test_worker_capacity_is_waiting_not_a_false_file_failure(monkeypatch):
    monkeypatch.setattr(source_io, "_MAX_PROBES", 1)
    monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 0.2)
    release = Event()
    first = asyncio.create_task(source_io.source_probe(("capacity",), release.wait, 10))
    try:
        await asyncio.sleep(0.01)
        with pytest.raises(source_io.SourceUnavailable, match="source_check_busy"):
            await source_io.source_probe(("another",), lambda: 1)
        with pytest.raises(source_io.SourceUnavailable, match="source_slow"):
            await first
        assert len(source_io._running) == 1
    finally:
        release.set()
        while ("capacity",) in source_io._running:
            await asyncio.sleep(0.001)


@pytest.mark.asyncio
async def test_cancellation_does_not_release_the_live_os_call(monkeypatch):
    release = Event()
    task = asyncio.create_task(source_io.source_probe(("cancel",), release.wait, 10))
    try:
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ("cancel",) in source_io._running
    finally:
        release.set()
        while ("cancel",) in source_io._running:
            await asyncio.sleep(0.001)


@pytest.mark.asyncio
async def test_batch_of_missing_sources_is_probed_once_per_tick(tmp_path, monkeypatch):
    path = tmp_path / "missing.3mf"
    calls = []
    original = SourceIdentity.of

    # The real of is keyword-aware (a captured snapshot passes its sha256);
    # a stub that is not turns the probe under test into a TypeError.
    def stat(file, *, sha256=None):
        calls.append(file)
        return original(file, sha256=sha256)

    monkeypatch.setattr(SourceIdentity, "of", stat)
    cache = PrintRequirementsCache()
    for _ in range(50):
        assert (await cache.read(path, 1)).reason == "source_unreadable"
    assert calls == [path]
    assert (await PrintRequirementsCache().read(path, 1)).reason == "source_unreadable"
    assert len(calls) == 2


async def _drain(key):
    while key in source_io._running:
        await asyncio.sleep(0.001)


@pytest.mark.asyncio
async def test_a_timeout_is_final_only_once_it_has_lasted_the_grace(monkeypatch, caplog):
    """A wait first; the same check timing out past the grace is final -- and both verdicts are logged."""
    monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 0.05)
    monkeypatch.setattr(source_io, "SOURCE_TIMEOUT_GRACE", 0.3)
    caplog.set_level(logging.WARNING, logger=source_io.__name__)
    release = Event()
    path = str(Path(__file__).resolve())
    key = ("identity", path, None)
    try:
        with pytest.raises(source_io.SourceUnavailable, match="source_slow"):
            await source_io.source_probe(key, release.wait, 10)
        await asyncio.sleep(0.35)
        with pytest.raises(source_io.SourceUnavailable, match="source_timeout"):
            await source_io.source_probe(key, release.wait, 10)
    finally:
        release.set()
        await _drain(key)
    lines = [r.getMessage() for r in caplog.records if r.name == source_io.__name__]
    assert any(f"identity of {path} did not answer" in line and "waiting" in line for line in lines), lines
    assert any("now a failure" in line for line in lines), lines
    assert any("finished" in line and "past its deadline" in line for line in lines), lines


@pytest.mark.asyncio
async def test_an_answer_in_time_ends_the_timing_out_streak(monkeypatch):
    monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 0.05)
    monkeypatch.setattr(source_io, "SOURCE_TIMEOUT_GRACE", 0.2)
    key = ("is_file", "plate.3mf")
    release = Event()
    try:
        with pytest.raises(source_io.SourceUnavailable, match="source_slow"):
            await source_io.source_probe(key, release.wait, 10)
    finally:
        release.set()
        await _drain(key)
    assert key in source_io._timing_out  # a late finish does not prove the source answers in time
    assert await source_io.source_probe(key, lambda: True) is True
    assert key not in source_io._timing_out
    await asyncio.sleep(0.25)
    release = Event()
    try:
        # The grace starts afresh: the earlier streak ended with an answer in time.
        with pytest.raises(source_io.SourceUnavailable, match="source_slow"):
            await source_io.source_probe(key, release.wait, 10)
    finally:
        release.set()
        await _drain(key)


@pytest.mark.asyncio
async def test_an_answer_in_time_stands_when_the_loop_woke_late(monkeypatch, caplog):
    """The check finished in time; the waiter woke after the deadline (a blocked loop). The answer is kept."""
    monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 0.2)
    caplog.set_level(logging.WARNING, logger=source_io.__name__)

    async def late_wait(futures, timeout):
        (wrapped,) = futures
        while not wrapped.done():
            await asyncio.sleep(0.001)
        return set(), futures  # as asyncio.wait answers when its timer fired first

    monkeypatch.setattr(source_io.asyncio, "wait", late_wait)
    assert await source_io.source_probe(("plate", "a.3mf", 1), lambda: 3) == 3
    assert not source_io._timing_out
    assert any("server resumed" in r.getMessage() for r in caplog.records if r.name == source_io.__name__)


@pytest.mark.asyncio
async def test_a_slow_answer_in_time_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(source_io, "SLOW_PROBE_SECONDS", 0.01)
    caplog.set_level(logging.WARNING, logger=source_io.__name__)
    assert await source_io.source_probe(("digest", "b.3mf"), lambda: time.sleep(0.03) or "md5") == "md5"
    await asyncio.sleep(0.01)
    assert any("digest was slow" in r.getMessage() for r in caplog.records if r.name == source_io.__name__)


@pytest.mark.asyncio
async def test_a_slow_requirements_read_is_a_wait_not_a_changed_source(tmp_path, monkeypatch):
    """The per-tick cache passes ``source_slow`` through, as it does ``source_check_busy`` -- never ``source_changed``."""
    from backend.app.services import filament_requirements

    monkeypatch.setattr(source_io, "SOURCE_IO_TIMEOUT", 0.05)
    path = tmp_path / "slow.3mf"
    path.write_bytes(b"x")
    release = Event()
    monkeypatch.setattr(filament_requirements, "read_print_requirements", lambda *a, **k: release.wait(10))
    try:
        assert (await PrintRequirementsCache().read(path, 1)).reason == "source_slow"
    finally:
        release.set()
        while any(key[0] == "requirements" for key in list(source_io._running)):
            await asyncio.sleep(0.001)
