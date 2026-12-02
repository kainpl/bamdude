"""Bounded, read-only source probes; a dead network mount must not own the event loop.

OS filesystem calls cannot be cancelled. Timed-out probes keep their slot and
are reused until they finish; they never fill asyncio's shared executor or
create an unbounded backlog. Daemon workers are not joined by executor shutdown.
Never submit writes, DB work or printer commands here: a probe may finish late.

**A timeout is final only when it lasts.** One check that did not answer within
``SOURCE_IO_TIMEOUT`` is ``source_slow`` -- a wait: the queues try again on their
next pass. The same check is ``source_timeout`` -- final, the job fails with
Retry -- only once it has kept timing out for ``SOURCE_TIMEOUT_GRACE`` without an
answer in time between. A single 5-second hiccup of a local disk stopped twenty
AutoQueue copies of one file for good (2026-12-01); a dead network mount still
ends as a visible failure, ten minutes later. ``source_unreadable`` (the OS said
no) stays final at once.

Every timeout, every late finish and every slow answer is logged with what was
checked, where, and how long the check itself took: a check that finished in
milliseconds behind a timeout means the server was late, not the disk.
"""

import asyncio
import logging
import os
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from threading import Lock, Thread

logger = logging.getLogger(__name__)

SOURCE_IO_TIMEOUT = 5.0
# How long one check may keep timing out before it is a failure rather than a wait.
SOURCE_TIMEOUT_GRACE = 600.0
# A check that answered in time but took this long is logged as slow.
SLOW_PROBE_SECONDS = 1.0
# A check that has not timed out for this long starts its grace afresh.
_FORGET_AFTER = 3600.0
_MAX_PROBES = 4
_lock = Lock()
SOURCE_FAILURES = frozenset({"source_unreadable", "source_timeout"})
# Reasons that say "not now": the caller waits and asks again on its next pass.
SOURCE_WAITS = frozenset({"source_check_busy", "source_slow"})


@dataclass
class _Probe:
    future: Future
    started: float
    deadline: float
    timed_out: bool = False  # some caller gave up on it: its finish is reported as late
    reported: str | None = None  # the verdict last logged: once per verdict, however many callers share it
    finished: float | None = None


@dataclass
class _TimingOut:
    since: float
    last: float = field(default=0.0)


_running: dict[tuple, _Probe] = {}
_timing_out: dict[tuple, _TimingOut] = {}


class SourceUnavailable(Exception):
    revision = None

    def __init__(self, reason="source_unreadable"):
        self.reason = reason
        super().__init__(reason)


def _describe(key) -> str:
    """What was checked, for the log: the kind of check and the file it read."""
    kind = key[0] if key else "?"
    path = next((part for part in key[1:] if isinstance(part, str) and os.path.isabs(part)), None)
    return f"{kind} of {path}" if path else str(kind)


def _finished(key, probe: _Probe, failed: BaseException | None) -> None:
    """Worker side, after the OS call returned: the evidence a timeout's log line cannot have."""
    finished = time.monotonic()
    took = finished - probe.started
    in_time = finished <= probe.deadline
    with _lock:
        probe.finished = finished
        _running.pop(key, None)
        if in_time and failed is None:
            # An answer in time ends the check's timing-out streak.
            _timing_out.pop(key, None)
        late = probe.timed_out
    outcome = "ok" if failed is None else type(failed).__name__
    if late:
        logger.warning(
            "Source check %s finished %.2fs after it started (%.2fs past its deadline): %s",
            _describe(key),
            took,
            finished - probe.deadline,
            outcome,
        )
    elif took >= SLOW_PROBE_SECONDS:
        logger.warning(
            "Source check %s was slow: %.2fs (deadline %.1fs): %s", _describe(key), took, SOURCE_IO_TIMEOUT, outcome
        )


def _timed_out(key, probe: _Probe) -> str:
    """Caller side: this check did not answer in time. ``source_slow`` until it has lasted the grace."""
    now = time.monotonic()
    with _lock:
        for stale in [k for k, streak in _timing_out.items() if now - streak.last > _FORGET_AFTER]:
            del _timing_out[stale]
        streak = _timing_out.get(key)
        if streak is None:
            streak = _timing_out[key] = _TimingOut(since=now)
        streak.last = now
        lasted = now - streak.since
        reason = "source_timeout" if lasted >= SOURCE_TIMEOUT_GRACE else "source_slow"
        probe.timed_out = True
        report, probe.reported = probe.reported != reason, reason
    if report:
        if reason == "source_timeout":
            verdict = f"timing out for {lasted:.0f}s: now a failure"
        else:
            verdict = f"timing out for {lasted:.0f}s, a failure after {SOURCE_TIMEOUT_GRACE:.0f}s: waiting"
        logger.warning(
            "Source check %s did not answer within %.1fs (still running, started %.2fs ago); %s",
            _describe(key),
            SOURCE_IO_TIMEOUT,
            now - probe.started,
            verdict,
        )
    return reason


async def source_probe(key, operation, *args, **kwargs):
    """Run a read-only operation with a deadline, coalescing outstanding probes."""
    with _lock:
        probe = _running.get(key)
        if probe is None:
            if len(_running) >= _MAX_PROBES:
                # Capacity is not evidence that this particular file is broken.
                logger.info("Source check %s waits: %d checks are still running", _describe(key), len(_running))
                raise SourceUnavailable("source_check_busy")
            started = time.monotonic()
            probe = _Probe(future=Future(), started=started, deadline=started + SOURCE_IO_TIMEOUT)
            _running[key] = probe
            current = probe

            def work():
                try:
                    result = operation(*args, **kwargs)
                except BaseException as exc:
                    _finished(key, current, exc)
                    current.future.set_exception(exc)
                else:
                    _finished(key, current, None)
                    current.future.set_result(result)

            Thread(target=work, name="source-probe", daemon=True).start()
    future = probe.future
    remaining = probe.deadline - time.monotonic()
    try:
        # A completed read must not fail merely because the event loop was
        # scheduled late while starting its worker.
        if future.done():
            return future.result()
        if remaining <= 0:
            raise SourceUnavailable(_timed_out(key, probe))
        # wait() leaves the wrapped future alive on timeout/cancellation, and
        # consumes any late exception without an orphaned asyncio warning.
        wrapped = asyncio.wrap_future(future)
        wrapped.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
        done, _ = await asyncio.wait({wrapped}, timeout=remaining)
        # The loop's timer may fire up to a clock tick early (~15 ms on Windows): a timeout is only a timeout once
        # the deadline has really passed, or a check answering in that gap would end its streak as "in time".
        while not done and not future.done() and (remaining := probe.deadline - time.monotonic()) > 0:
            done, _ = await asyncio.wait({wrapped}, timeout=remaining)
        if not done:
            if future.done():
                # The answer is here and the loop woke after the deadline: it stands. When the
                # check itself was in time, the loop was blocked -- the disk was not slow.
                if probe.finished is not None and probe.finished <= probe.deadline:
                    logger.warning(
                        "Source check %s answered in %.2fs, but the server resumed %.2fs after the deadline",
                        _describe(key),
                        probe.finished - probe.started,
                        time.monotonic() - probe.deadline,
                    )
                return future.result()
            raise SourceUnavailable(_timed_out(key, probe))
        return wrapped.result()
    except OSError as exc:
        raise SourceUnavailable() from exc


async def require_source_file(path):
    if not await source_probe(("is_file", str(path)), path.is_file):
        raise SourceUnavailable()
