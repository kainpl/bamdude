"""The tunnel program: BamDude's own build on cloudflared's packages, which reaches one port of this computer only.

One owner runs one program at a time, looks after it and starts it again when it ends by itself. Its key goes to it
through standard input: never a command line, the environment or a log.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from typing import Literal

from backend.app.core.config import settings
from backend.app.services.preview_process import PreviewProcess, SpawnUnproven
from backend.app.services.preview_protocol import PreviewError

logger = logging.getLogger(__name__)

# "refused": Cloudflare does not take the key any more, and a new one is needed. "misused": started in a way this
# program does not know, and another start would not help. The other two may pass.
TunnelExit = Literal["failed", "refused", "misused", "crashed", "unproven"]

PAUSES = (1.0, 5.0, 30.0, 60.0)
# After running this long, what ended it is another trouble than the last one: the pauses begin anew.
STEADY_SECONDS = 600.0
_HOST = "backend.app.tunnel_host"
_LOOK_SECONDS = 0.2
_TAIL = 4000


def tunnel_available() -> tuple[bool, str | None]:
    """Whether this computer has the program: its version, or why not."""
    try:
        import bamdude_tunnel

        bamdude_tunnel.binary_path()
        return True, bamdude_tunnel.tunnel_version()
    except (ImportError, FileNotFoundError):
        return False, "missing"


def pause_after(failures: int) -> float:
    return PAUSES[min(failures, len(PAUSES)) - 1]


def _command() -> list[str]:
    import bamdude_tunnel

    return [str(bamdude_tunnel.binary_path())]


def _exit(code: int, told: bool) -> TunnelExit:
    if code == 3:
        return "refused"
    if code == 64:
        return "misused"
    return "failed" if told and code == 1 else "crashed"


class TunnelProgram:
    def __init__(self, on_event: Callable[[dict], None]) -> None:
        """``on_event`` hears, on the loop, what the program says, and ``{"event": "ended", "exit": …}`` after it."""
        self._on_event = on_event
        self.ready = 0  # how many connections to Cloudflare are up
        self.exit: TunnelExit | None = None  # why it does not run, if nobody stopped it
        self._task: asyncio.Task | None = None
        self._process: PreviewProcess | None = None
        self._ending: asyncio.Future | None = None
        self._lost = False  # a start failed and may have left something behind
        self._run: object | None = None
        self._failed: dict | None = None
        self._changing = asyncio.Lock()

    @property
    def tail(self) -> str:
        """The program's last words."""
        return bytes(self._process.tail[-_TAIL:]).decode("utf-8", "replace") if self._process else ""

    async def start(self, key: str, port: int) -> None:
        """Run it with this key; one that runs is stopped first."""
        async with self._changing:
            await self._stop()
            self._task = asyncio.create_task(self._keep(key, port), name="remote-tunnel")

    async def stop(self) -> None:
        """End it, and prove that it ended: without the proof this fails, and there is no next one."""
        async with self._changing:
            await self._stop()

    async def _stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])
            self._task = None
        self._run = None
        await self._end()
        self.ready, self.exit = 0, None

    async def _end(self) -> None:
        """Prove that the last program is gone. Whoever is cancelled here leaves the same end to the next caller."""
        if self._lost:
            raise PreviewError("unavailable")
        if self._process is None:
            return
        if self._ending is None:
            self._ending = asyncio.ensure_future(asyncio.to_thread(self._process.stop))
        try:
            await asyncio.shield(self._ending)
        except Exception:
            self._ending = None
            raise
        self._process = self._ending = None

    async def _keep(self, key: str, port: int) -> None:
        failures = 0
        while True:
            began = time.monotonic()
            self._failed = None
            try:
                code = await self._once(key, port)
                why = f"{self._failed.get('code')}: {self._failed.get('message')}" if self._failed else f"code {code}"
                ended, words = _exit(code, self._failed is not None), self.tail
                await self._end()
            except (SpawnUnproven, PreviewError) as exc:
                self._lost = self._lost or isinstance(exc, SpawnUnproven)
                self.ready, self.exit = 0, "unproven"
                logger.error("The tunnel program: its end could not be proven, so it is not started again")
                self._on_event({"event": "ended", "exit": self.exit})
                return
            except OSError as exc:
                why, ended, words = f"it did not start: {exc}", "crashed", ""
            self.ready, self.exit = 0, ended
            self._on_event({"event": "ended", "exit": ended})
            if ended == "refused":
                logger.warning("The tunnel program: Cloudflare does not take its key any more (%s)", why)
                return
            if ended == "misused":
                logger.error("The tunnel program was started wrongly, another start would not help (%s)", why)
                return
            failures = 1 if time.monotonic() - began > STEADY_SECONDS else failures + 1
            pause = pause_after(failures)
            logger.warning("The tunnel program %s (%s); started again in %.0f s", ended, why, pause)
            if ended == "crashed" and words:
                logger.warning("The last words of the tunnel program:\n%s", words)
            await asyncio.sleep(pause)

    async def _once(self, key: str, port: int) -> int:
        """One program from its start to its end, and the code it ended with."""
        loop, run = asyncio.get_running_loop(), object()
        self._run = run

        def on_line(line: bytes) -> None:
            with contextlib.suppress(RuntimeError):  # the loop is closed: BamDude has stopped
                loop.call_soon_threadsafe(self._hear, run, line)

        def spawn() -> None:
            bootstrap = {"command": [*_command(), "--origin", f"http://127.0.0.1:{port}"], "key": key}
            self._process = PreviewProcess(_HOST, bootstrap, settings.temp_dir / "tunnel", on_line=on_line)

        spawning = asyncio.ensure_future(asyncio.to_thread(spawn))
        try:
            await asyncio.shield(spawning)
        except asyncio.CancelledError:
            while not spawning.done():  # a thread cannot be cancelled, and what it starts has to have an owner
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.wait([spawning])
            raise
        self.exit = None
        process = self._process
        while (code := process.process.poll()) is None:
            await asyncio.sleep(_LOOK_SECONDS)
        await asyncio.to_thread(process.reader.join, 5)  # its last words are heard before its end is told
        return code

    def _hear(self, run: object, line: bytes) -> None:
        if run is not self._run:
            return
        try:
            said = json.loads(line)
        except ValueError:
            return
        # cloudflared's log comes the same way; its lines have a level, and some an "event" of their own.
        if not isinstance(said, dict) or "level" in said or not isinstance(said.get("event"), str):
            return
        if said["event"] == "starting":
            logger.info("The tunnel program %s has started", said.get("version"))
        elif said["event"] == "line":
            before, self.ready = self.ready, said["ready"]
            if self.ready and not before:
                logger.info("The tunnel is open (%s, %s)", said.get("protocol"), said.get("location"))
            elif before and not self.ready:
                logger.warning("The tunnel has lost its last connection to Cloudflare")
        elif said["event"] == "failed":
            self._failed = said
        self._on_event(said)
