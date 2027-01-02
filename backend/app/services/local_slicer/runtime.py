"""The slicers installed on this computer, as slicing sees them: which is there, whether it is ready, and its client.

One task per slicer looks for the program, fetches OrcaSlicer's presets, starts the slicing service and starts it
again after a crash; it alone changes the slicer's state. A service that is not the current one any more (another
version was installed, the person chose the sidecar) ends after its last request.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Collection
from pathlib import Path

from backend.app.services.local_slicer import discovery, generation, orca_presets
from backend.app.services.local_slicer.bundle import BundleMismatch, verified_bundle
from backend.app.services.local_slicer.discovery import Installed, Missing
from backend.app.services.local_slicer.generation import Generation, StartFailed
from backend.app.services.local_slicer.private_folder import private_folder
from backend.app.services.slicer_routing import SLICER_KINDS, SlicerKind, SlicerState, SlicerTarget, slicer_label

logger = logging.getLogger(__name__)

#: States that pass by themselves within seconds: worth waiting for.
PASSING: frozenset[SlicerState] = frozenset({"starting", "restarting"})
WAIT_SECONDS = 15.0
RESCAN_SECONDS = 5.0
#: The program is looked at again before a slice, at most this often.
LOOK_SECONDS = 5.0
RESTART_DELAYS = (1.0, 5.0, 30.0, 60.0)
CRASHES, CRASHES_WITHIN = 5, 600.0
_WATCH_SECONDS = 1.0


def checked_version(kind: SlicerKind) -> str | None:
    """The version this BamDude was checked with: the one its sidecar is pinned to."""
    from backend.app.services.slicer_cli_refusals import mirrored_tag

    return mirrored_tag("bambu" if kind == "bambu_studio" else "orca")


class _Slicer:
    def __init__(self, kind: SlicerKind, root: Path, leaving: dict[Generation, asyncio.Task]) -> None:
        self.kind = kind
        self.name = slicer_label(kind)
        self._root = root
        self._leaving = leaving
        self.current: Generation | None = None
        self._asked = asyncio.Event()
        self._moved = asyncio.Event()
        self.state: SlicerState = "starting"
        self.found: Installed | Missing | None = None
        self.reason: str | None = None
        self.downloaded: int | None = None
        self.restarts = 0
        self._crashes: deque[float] = deque()
        self._looked = float("-inf")
        self._task = asyncio.create_task(self._run(), name=f"local-slicer-{kind}")

    # -- asked from outside

    def again(self) -> None:
        """Look for the program, or try once more, now: the person asked."""
        self._crashes.clear()
        if self.state != "ready":
            self._to("starting")
        self._asked.set()

    def stop(self) -> asyncio.Task:
        """Give this slicer up now; the task answered ends once a start or a download it was in has let go."""
        self._task.cancel()
        self._retire()
        return self._task

    async def look(self) -> None:
        """Notice that the program was updated, installed or removed since."""
        now = time.monotonic()
        if self.state in PASSING or self.state == "presets_downloading" or now - self._looked < LOOK_SECONDS:
            return
        self._looked = now
        found = await asyncio.to_thread(discovery.find, self.kind)
        if found != self.found and self.state not in PASSING:
            self._crashes.clear()
            self._to("starting")
            self._asked.set()

    async def settled(self, seconds: float) -> None:
        """Wait, at most so long, until the state is not a passing one."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while self.state in PASSING:
                    await self._moved.wait()

    # -- the slicer's own task

    def _to(self, state: SlicerState, reason: str | None = None) -> None:
        self.state, self.reason = state, reason
        self._moved.set()
        self._moved = asyncio.Event()

    async def _wait_asked(self, seconds: float | None = None) -> bool:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._asked.wait()
        asked = self._asked.is_set()
        self._asked.clear()
        return asked

    def _retire(self) -> None:
        old, self.current = self.current, None
        if old is not None:
            self._leaving[old] = asyncio.create_task(self._leave(old), name=f"local-slicer-leaves-{self.kind}")

    async def _leave(self, old: Generation) -> None:
        while old.alive and not old.idle:
            await asyncio.sleep(_WATCH_SECONDS)
        await old.stop()
        self._leaving.pop(old, None)
        logger.info("%s %s on this computer: its slicing service was stopped", self.name, old.installed.version)

    async def _run(self) -> None:
        while True:
            try:
                await self._round()
            except Exception as exc:  # the task must outlive whatever nobody thought of
                logger.exception("%s on this computer: the slicing service could not be run", self.name)
                self._to("failed", type(exc).__name__)
                await self._wait_asked()

    async def _round(self) -> None:
        self._looked = time.monotonic()
        found = await asyncio.to_thread(discovery.find, self.kind)
        if self.current is not None and self.current.alive and found == self.current.installed:
            self.found = found
            self._to("ready")
            return await self._watch(self.current)
        self._retire()
        self.found = found
        if isinstance(found, Missing):
            logger.info(
                "%s on this computer: %s%s", self.name, found.state, f" ({found.detail})" if found.detail else ""
            )
            self._to(found.state)
            await self._wait_asked()
            return None
        try:
            await asyncio.to_thread(private_folder, self._root)
        except OSError as exc:
            logger.error("%s on this computer: its working folder cannot be used: %s", self.name, exc)
            self._to("failed", "folder")
            await self._wait_asked()
            return None
        try:
            presets = await self._presets(found)
        except orca_presets.PresetsFailed as exc:
            logger.warning("OrcaSlicer %s: its presets could not be downloaded: %s", found.version, exc)
            self._to("presets_failed", exc.reason)
            await self._wait_asked()
            return None
        node = await asyncio.to_thread(self._node)
        if node is None:
            logger.warning("%s on this computer: BamDude's own Node.js is missing", self.name)
            self._to("runtime_missing")
            await self._wait_asked()
            return None
        self._to("restarting" if self._crashes else "starting")
        began = time.monotonic()
        try:
            bundle = await asyncio.to_thread(verified_bundle)
        except BundleMismatch as exc:
            logger.error("%s on this computer: %s", self.name, exc)
            self._to("failed", "bundle")
            await self._wait_asked()
            return None
        service = Generation(self._root, self.kind, found, node=node, bundle=bundle, presets=presets)
        try:
            await service.start()
        except StartFailed as exc:
            return await self._crashed(f"it did not start: {exc}", service)
        self.current = service
        logger.info(
            "%s %s on this computer is ready to slice (%.1f s)", self.name, found.version, time.monotonic() - began
        )
        self._to("ready")
        if self.kind == "orcaslicer" and not self._leaving:
            await asyncio.to_thread(orca_presets.keep_only, self._root, found.version)
        return await self._watch(service)

    async def _watch(self, service: Generation) -> None:
        while service.alive:
            if await self._wait_asked(_WATCH_SECONDS):
                return None
        self.current = None
        code = service.exit_code
        await service.stop()
        return await self._crashed(f"it ended with code {code}", service)

    async def _crashed(self, what: str, service: Generation) -> None:
        now = time.monotonic()
        self._crashes.append(now)
        while now - self._crashes[0] > CRASHES_WITHIN:
            self._crashes.popleft()
        if len(self._crashes) >= CRASHES:
            logger.error(
                "%s on this computer: %s; %d failures in a row, not started again until asked. Its last words:\n%s",
                self.name,
                what,
                len(self._crashes),
                service.tail or "(none)",
            )
            self._to("failed", "crashed")
            await self._wait_asked()
            return
        delay = RESTART_DELAYS[min(len(self._crashes), len(RESTART_DELAYS)) - 1]
        logger.warning("%s on this computer: %s; started again in %.0f s", self.name, what, delay)
        self.restarts += 1
        self._to("restarting")
        await self._wait_asked(delay)

    @staticmethod
    def _node() -> Path | None:
        from backend.app.core.config import settings
        from backend.app.services import render_runtime

        try:
            node = render_runtime.locate(settings.app_dir)
        except render_runtime.UnsupportedPlatform:
            return None
        return node.executable if node else None

    async def _presets(self, found: Installed) -> Path | None:
        """OrcaSlicer's presets for this very version, fetched when they are not here; Bambu Studio's lie beside it."""
        if self.kind != "orcaslicer":
            return None
        have = await asyncio.to_thread(orca_presets.installed_presets, self._root, found.version)
        if have is not None:
            return have
        self.downloaded = 0
        self._to("presets_downloading")
        began = time.monotonic()

        def progress(done: int) -> None:
            self.downloaded = done

        cancelled = threading.Event()
        fetching = asyncio.ensure_future(
            asyncio.to_thread(orca_presets.download, self._root, found.version, progress, cancelled)
        )
        try:
            folder = await asyncio.shield(fetching)
        except asyncio.CancelledError:
            cancelled.set()
            await asyncio.gather(fetching, return_exceptions=True)
            raise
        finally:
            self.downloaded = None
        logger.info("OrcaSlicer %s: its presets were downloaded (%.0f s)", found.version, time.monotonic() - began)
        return folder


class LocalSlicers:
    def __init__(self, root: Path | None = None) -> None:
        self._given_root = root
        self._leaving: dict[Generation, asyncio.Task] = {}
        self._ending: set[asyncio.Task] = set()
        self._slicers: dict[SlicerKind, _Slicer] = {}
        self._closed = False

    @property
    def _root(self) -> Path:
        from backend.app.core.config import settings

        return self._given_root or settings.data_dir / "slicer-local"

    def _run(self, kind: SlicerKind) -> _Slicer:
        if kind not in self._slicers:
            self._slicers[kind] = _Slicer(kind, self._root, self._leaving)
        return self._slicers[kind]

    def _stop(self, kind: SlicerKind) -> None:
        slicer = self._slicers.pop(kind, None)
        if slicer is not None:
            ending = slicer.stop()
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    async def startup(self, wanted: Collection[SlicerKind]) -> None:
        self._closed = False
        await asyncio.to_thread(generation.clear_leftovers, self._root)
        self.apply(wanted)

    def apply(self, wanted: Collection[SlicerKind]) -> None:
        """Run the slicing service of these slicers and of no other."""
        for kind in SLICER_KINDS:
            if kind not in wanted:
                self._stop(kind)
            elif not self._closed:
                self._run(kind)

    async def rescan(self) -> None:
        """Look for the chosen slicers again and try once more with one that had given up."""
        slicers = [slicer for slicer in self._slicers.values() if slicer.state != "presets_downloading"]
        for slicer in slicers:
            slicer.again()
        for slicer in slicers:
            await slicer.settled(RESCAN_SECONDS)

    async def target(self, kind: SlicerKind, *, wait: bool = True) -> SlicerTarget:
        """This slicer for one request, started if it does not run yet, a starting one given a few seconds.

        Without ``wait`` for whoever only asks how it is: nothing is started for that.
        """
        if self._closed:
            return SlicerTarget(kind, "installed", state="failed")
        if not wait and kind not in self._slicers:
            found = await asyncio.to_thread(discovery.find, kind)
            return SlicerTarget(kind, "installed", state=found.state if isinstance(found, Missing) else "starting")
        slicer = self._run(kind)
        await slicer.look()
        if wait:
            await slicer.settled(WAIT_SECONDS)
        service = slicer.current
        if slicer.state != "ready" or service is None:
            return SlicerTarget(kind, "installed", state=slicer.state)
        service.client.last_used = time.monotonic()  # it stays for the requests this target is taken for
        return SlicerTarget(
            kind, "installed", service.base_url, version=service.installed.version, client=service.client
        )

    async def status(self, kind: SlicerKind) -> dict:
        """What the settings page shows about this slicer, chosen or not. The path is for administrators."""
        slicer = self._slicers.get(kind)
        if slicer is not None:
            await slicer.look()
            found, state = slicer.found, slicer.state
        else:
            found = await asyncio.to_thread(discovery.find, kind)
            state = found.state if isinstance(found, Missing) else "available"
        service = slicer.current if slicer else None
        return {
            "state": state,
            "reason": slicer.reason if slicer else None,
            "version": found.version if found else None,
            "path": str(found.path.parent) if found and found.path else None,
            "checked_version": checked_version(kind),
            "downloaded_bytes": slicer.downloaded if slicer else None,
            "restarts": slicer.restarts if slicer else 0,
            "sidecar_version": str(service.bundle.sidecar_version) if service else None,
            "sidecar_node_version": service.node_version if service else None,
            "sidecar_commit": service.bundle.commit if service else None,
        }

    async def shutdown(self) -> None:
        """End every service, running slices included: BamDude stops."""
        self._closed = True
        for kind in SLICER_KINDS:
            self._stop(kind)
        await asyncio.gather(*self._ending, return_exceptions=True)
        leaving = dict(self._leaving)
        for task in leaving.values():
            task.cancel()
        await asyncio.gather(*leaving.values(), return_exceptions=True)
        await asyncio.gather(*(old.stop() for old in leaving), return_exceptions=True)
        self._leaving.clear()


local_slicers = LocalSlicers()
