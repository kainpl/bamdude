"""The farm asks its own address from outside.

The tunnel program knows that it is connected, not that the address leads here, nor whether the page people get
there is this farm's. Whoever took over the address, or changed the page on the way, is seen only from outside.
"""

import asyncio
import hashlib
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Literal

import httpx

from backend.app.services.remote_access.entrance import PROBE
from backend.app.services.remote_access.page import Page, page_on_disk, without_carriage_returns

logger = logging.getLogger(__name__)

Seen = Literal["fine", "not_arrived", "someone_else", "page_differs", "no_internet"]
Verdict = Literal["nothing", "restart", "tell", "stop"]

FIRST_LOOK = 15.0
SOON = 30.0
USUALLY = 300.0
# Cloudflare's edges learn of an address and of its page one after another, some after a minute or two.
SETTLES = 150.0
FILES_EVERY = 86400.0

_RESTARTS = 3
_AGAIN = 6  # once it was told: a restart every so many looks, half an hour
_PATIENCE = 30.0
_MOST = 16 * 1024 * 1024
_STATE = "x-bamdude-state"  # the cloud's own page, in place of a farm that is away

_now = time.monotonic
_sleep = asyncio.sleep


def _misses(history: Sequence[Seen]) -> int:
    """How many times in a row, up to now, nothing arrived. Without the internet nothing is learned."""
    misses = 0
    for seen in reversed(history):
        if seen == "not_arrived":
            misses += 1
        elif seen != "no_internet":
            break
    return misses


def decide(history: Sequence[Seen]) -> Verdict:
    """What the last look asks for. One look alone never asks for anything."""
    learned = [seen for seen in history if seen != "no_internet"]
    if not learned or history[-1] == "no_internet":
        return "nothing"
    if len(learned) > 1 and {*learned[-2:]} <= {"someone_else", "page_differs"}:
        return "stop"
    misses, told = _misses(history), 2 * _RESTARTS + 2
    if misses == told:
        return "tell"
    if misses > told:
        return "restart" if (misses - told) % _AGAIN == 0 else "nothing"
    return "restart" if misses and misses % 2 == 0 else "nothing"


# A page is changed on the way only for whoever asks for HTML, so it is asked for as a browser does.
_ASKS = {"User-Agent": "BamDude", "Accept": "text/html,*/*;q=0.8"}


class SelfCheck:
    def __init__(
        self,
        host: str,
        page: Page,
        online: Callable[[], bool],
        *,
        page_on_disk: Callable[[], Awaitable[Page]] = page_on_disk,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """``online`` says whether BamDude Cloud is reached: without it a silence is not the tunnel's."""
        self._address = f"https://{host}"
        self._page = page
        self._online = online
        self._page_on_disk = page_on_disk
        self._transport = transport
        self._answers: dict[str, str] = {}
        self._files_read: float | None = None

    def answer(self, nonce: str) -> str | None:
        """For the entrance: the answer to a question of ours, once."""
        return self._answers.pop(nonce, None)

    async def run_once(self) -> Seen:
        try:
            async with (
                asyncio.timeout(_PATIENCE),
                httpx.AsyncClient(timeout=_PATIENCE, transport=self._transport, headers=_ASKS) as client,
            ):
                return await self._look(client)
        except (httpx.HTTPError, TimeoutError) as exc:
            logger.debug("The farm's address did not answer: %s", type(exc).__name__)
            return "not_arrived" if self._online() else "no_internet"

    async def _look(self, client: httpx.AsyncClient) -> Seen:
        nonce, expected = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self._answers = {nonce: expected}
        try:
            said = await self._get(client, PROBE + nonce)
        finally:
            self._answers = {}
        if said is None:
            return "not_arrived"
        if not secrets.compare_digest(said, expected.encode()):
            return "someone_else"
        seen = await self._is(client, self._page)
        if seen == "page_differs":
            # An update has put the next version's page on the disk and waits for the restart.
            now = await self._page_on_disk()
            if now.fingerprint != self._page.fingerprint:
                seen = await self._is(client, now)
        return seen

    async def _is(self, client: httpx.AsyncClient, page: Page) -> Seen:
        seen = await self._same(client, "/", page.files["index.html"])
        if seen == "fine" and (self._files_read is None or _now() - self._files_read >= FILES_EVERY):
            for path in page.entry:
                if (seen := await self._same(client, path, page.files[path[1:]])) != "fine":
                    return seen
            self._files_read = _now()
        return seen

    async def _same(self, client: httpx.AsyncClient, path: str, digest: str) -> Seen:
        body = await self._get(client, path)
        if body is None:
            return "not_arrived"
        same = hashlib.sha256(without_carriage_returns(body)).hexdigest() == digest
        return "fine" if same else "page_differs"

    async def _get(self, client: httpx.AsyncClient, path: str) -> bytes | None:
        """What is there. ``None``: a refusal, a check of Cloudflare's or the cloud's own page, nobody's answer."""
        async with client.stream("GET", self._address + path) as response:
            if response.status_code != 200 or "cf-mitigated" in response.headers or _STATE in response.headers:
                return None
            body = bytearray()
            async for part in response.aiter_bytes():
                body += part
                if len(body) > _MOST:
                    break
            return bytes(body)

    async def watch(self, history: list[Seen]) -> AsyncIterator[tuple[Seen, Verdict]]:
        """From the moment the tunnel opened: one look after another, and what each asks for.

        ``history`` is what was seen since it was last fine; the caller keeps it over restarts of the tunnel.
        """
        opened, arrived = _now(), False
        await _sleep(FIRST_LOOK)
        while True:
            seen = await self.run_once()
            if seen == "fine":
                arrived = True
                history.clear()
                yield seen, "nothing"
            elif arrived or _now() - opened >= SETTLES:
                history.append(seen)
                yield seen, decide(history)
            await _sleep(USUALLY if arrived or _misses(history) > 2 * _RESTARTS + 1 else SOON)
