"""A blocked event loop is logged with the stack that blocked it, while it is blocked."""

import asyncio
import logging
import time

import pytest

from backend.app.core import loop_watchdog as module
from backend.app.core.loop_watchdog import LoopWatchdog


def _block_the_loop_synchronously(seconds):
    time.sleep(seconds)  # the culprit the watchdog has to name


@pytest.mark.asyncio
async def test_a_blocked_loop_is_logged_with_its_stack_and_its_duration(monkeypatch, caplog):
    monkeypatch.setattr(module, "BEAT_SECONDS", 0.02)
    monkeypatch.setattr(module, "LATE_SECONDS", 0.2)
    monkeypatch.setattr(module, "DUMP_AFTER_SECONDS", 0.3)
    monkeypatch.setattr(module, "_WATCH_SECONDS", 0.05)
    caplog.set_level(logging.WARNING, logger=module.__name__)
    watchdog = LoopWatchdog()
    watchdog.start()
    try:
        await asyncio.sleep(0.1)
        _block_the_loop_synchronously(0.8)
        await asyncio.sleep(0.1)
    finally:
        await watchdog.stop()
    lines = [r.getMessage() for r in caplog.records if r.name == module.__name__]
    dumps = [line for line in lines if "has been blocked" in line]
    assert len(dumps) == 1, lines  # once per block
    assert "_block_the_loop_synchronously" in dumps[0]
    assert any("was blocked for" in line and "stack is logged above" in line for line in lines), lines
    assert not watchdog.running


@pytest.mark.asyncio
async def test_a_healthy_loop_logs_nothing_and_stops_cleanly(monkeypatch, caplog):
    monkeypatch.setattr(module, "BEAT_SECONDS", 0.02)
    monkeypatch.setattr(module, "_WATCH_SECONDS", 0.05)
    caplog.set_level(logging.WARNING, logger=module.__name__)
    watchdog = LoopWatchdog()
    watchdog.start()
    watchdog.start()  # a second start is a no-op, not a second beater
    await asyncio.sleep(0.2)
    thread = watchdog._thread
    await watchdog.stop()
    assert not [r for r in caplog.records if r.name == module.__name__]
    assert thread is not None and not thread.is_alive()
