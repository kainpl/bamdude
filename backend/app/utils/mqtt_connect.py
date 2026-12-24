"""Waiting for an MQTT broker's first answer."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

#: How long a connect waits for the broker before it is left to arrive by itself.
CONNECT_WAIT_SECONDS = 1.0
_POLL_SECONDS = 0.02


async def wait_until_connected(connected: Callable[[], bool]) -> None:
    """Return as soon as ``connected()`` holds, or after :data:`CONNECT_WAIT_SECONDS`.

    The answer arrives in paho's network thread, so it is polled for rather than awaited (upstream 23bdf31e4).
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONNECT_WAIT_SECONDS
    while not connected() and loop.time() < deadline:
        await asyncio.sleep(_POLL_SECONDS)
