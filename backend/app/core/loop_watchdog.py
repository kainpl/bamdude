"""The event loop's watchdog: a blocked loop is logged with what blocked it.

Everything this server does -- MQTT, the queues, the web answers, the file checks
with their 5-second deadline -- shares one event loop. When something blocks it
(a synchronous call that should have been offloaded, a slow disk under a sync
read, a long CPU step), all of it stops at once, and afterwards the logs show
only the consequences: dropped websockets, a source check "timing out" whose OS
call took milliseconds. This module records the cause.

* A task on the loop beats every :data:`BEAT_SECONDS`. A beat that comes
  :data:`LATE_SECONDS` or more late is logged afterwards with how long the loop
  was blocked.
* A daemon thread watches the beat. When the loop has been blocked for
  :data:`DUMP_AFTER_SECONDS`, it logs the loop thread's current stack -- while
  the block is still on, which is the only moment the culprit is on it. Once per
  block.

Started by ``main.lifespan`` and stopped there; nothing else starts it.
"""

import asyncio
import contextlib
import logging
import sys
import threading
import time
import traceback

logger = logging.getLogger(__name__)

BEAT_SECONDS = 0.25
LATE_SECONDS = 1.0
DUMP_AFTER_SECONDS = 2.0
_WATCH_SECONDS = 0.5
_STACK_LIMIT = 30


class LoopWatchdog:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._loop_thread: int | None = None
        self._beat = 0.0
        self._dumped = 0  # blocks whose stack was logged

    @property
    def running(self) -> bool:
        return self._task is not None

    def start(self) -> None:
        if self._task is not None:
            return
        self._loop_thread = threading.get_ident()
        self._beat = time.monotonic()
        self._stop = threading.Event()
        self._task = asyncio.get_running_loop().create_task(self._beater(), name="loop-watchdog")
        self._thread = threading.Thread(target=self._watch, name="loop-watchdog", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        task, thread = self._task, self._thread
        self._task = self._thread = None
        self._stop.set()
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if thread is not None:
            await asyncio.to_thread(thread.join, 2 * _WATCH_SECONDS)

    async def _beater(self) -> None:
        while True:
            before = time.monotonic()
            await asyncio.sleep(BEAT_SECONDS)
            now = time.monotonic()
            self._beat = now
            late = now - before - BEAT_SECONDS
            if late >= LATE_SECONDS:
                logger.warning(
                    "The event loop was blocked for %.2fs%s",
                    late,
                    " (its stack is logged above)" if late >= DUMP_AFTER_SECONDS else "",
                )

    def _watch(self) -> None:
        dumped_for = None
        while not self._stop.wait(_WATCH_SECONDS):
            beat = self._beat
            blocked = time.monotonic() - beat - BEAT_SECONDS
            if blocked < DUMP_AFTER_SECONDS or dumped_for == beat:
                continue
            dumped_for = beat
            self._dumped += 1
            frame = sys._current_frames().get(self._loop_thread)
            stack = "".join(traceback.format_stack(frame, limit=_STACK_LIMIT)) if frame else "  (not available)\n"
            logger.warning("The event loop has been blocked for %.1fs; it is running:\n%s", blocked, stack.rstrip())


loop_watchdog = LoopWatchdog()
