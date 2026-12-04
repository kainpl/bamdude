"""A share that does not answer never holds a page (final review, Important 5).

The version-lag marks read each share file's size and time to know whether its stored hash stands. The queue pages
are polled; a NAS that stalls must not park the request, nor a new thread on every poll: past the bound the share
is "unknown, no mark", and while one stat still hangs no other is started.
"""

from __future__ import annotations

import asyncio
import threading
import time

from backend.app.services import version_lag

FILES = [(1, "share/a.3mf", "h", 1, None), (2, "share/b.3mf", "h", 1, None)]


async def test_a_stalled_share_answers_unknown_within_the_bound(monkeypatch):
    release = threading.Event()
    started = []

    def stalled(*_facts):
        started.append(threading.current_thread().name)
        release.wait(10)
        return False

    monkeypatch.setattr(version_lag, "_stale", stalled)
    monkeypatch.setattr(version_lag, "SHARE_STAT_SECONDS", 0.2)
    try:
        began = time.monotonic()
        first = await version_lag.stale_shares(FILES)
        second = await version_lag.stale_shares(FILES)
        elapsed = time.monotonic() - began

        assert first == second == {1, 2}  # unknown: no mark
        assert elapsed < 1.5
        assert len(started) == 1  # the second poll started no thread behind the stalled one
    finally:
        release.set()
        await asyncio.sleep(0.05)


async def test_a_share_that_answers_is_read(monkeypatch):
    monkeypatch.setattr(version_lag, "_stale", lambda path, *_: path.endswith("b.3mf"))

    assert await version_lag.stale_shares(FILES) == {2}
