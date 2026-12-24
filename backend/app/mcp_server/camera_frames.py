"""Captures an assistant asked for, kept through the short time its client waits.

An MCP call is answered within ten seconds on both sides of the connection, and a camera may need
more. A capture therefore outlives the call that started it: the call says «try again», and the next
one joins the running capture or takes its frame instead of dialling the camera anew. The runtime owns
these tasks and ends them when it drains (a restore, MCP switched off, shutdown).
"""

import asyncio
from collections.abc import Awaitable, Callable, Hashable
from datetime import UTC, datetime

#: How long a frame nobody was waiting for any more is kept for the next call.
LATE_SECONDS = 20.0


class CameraFrames:
    def __init__(self):
        self._captures: dict[Hashable, asyncio.Task] = {}

    def running(self) -> set[asyncio.Task]:
        return {task for task in self._captures.values() if not task.done()}

    def _forget(self, source: Hashable, task: asyncio.Task) -> None:
        if self._captures.get(source) is task:
            del self._captures[source]

    async def take(
        self, source: Hashable, capture: Callable[[], Awaitable[bytes]], wait: float
    ) -> tuple[bytes, datetime] | None:
        """The frame of ``source`` and when it came, or None when the capture goes on past ``wait``.

        What the capture raised is raised here. ``source`` names the camera, not only its printer: a
        printer whose camera was changed meanwhile is another source.
        """
        task = self._captures.get(source)
        if task is None or task.cancelled():

            async def shoot():
                return await capture(), datetime.now(UTC)

            task = self._captures[source] = asyncio.create_task(shoot(), name="mcp-camera-capture")

            def finished(done: asyncio.Task) -> None:
                if done.cancelled():
                    self._forget(source, done)
                    return
                done.exception()  # retrieved here: there may be nobody left to raise it to
                asyncio.get_running_loop().call_later(LATE_SECONDS, self._forget, source, done)

            task.add_done_callback(finished)
        done, _ = await asyncio.wait({task}, timeout=wait)
        if not done:
            return None
        self._forget(source, task)
        return task.result()
