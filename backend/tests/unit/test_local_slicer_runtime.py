"""The service of an installed slicer: started, asked, restarted, replaced and stopped.

A stand-in service (plain Node, no slicer) runs where the vendored one would, through the real guardian; the
runtime's own tests use a stand-in generation.
"""

import asyncio
import json
import logging
import os
import shutil
import textwrap
import time
from pathlib import Path

import httpx
import psutil
import pytest

from backend.app.services.local_slicer import discovery, generation, orca_presets, runtime
from backend.app.services.local_slicer.bundle import Bundle, verified_bundle
from backend.app.services.local_slicer.discovery import Installed, Missing
from backend.app.services.local_slicer.generation import Generation, StartFailed
from backend.app.services.local_slicer.runtime import LocalSlicers
from backend.app.services.slicer_api import SidecarVersion

pytestmark = pytest.mark.asyncio

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node.js is not on this machine")

SERVICE = """
import http from "node:http";
import { writeFileSync, renameSync } from "node:fs";
import { spawn } from "node:child_process";
const token = process.env.SIDECAR_TOKEN, ready = process.env.READY_FILE;
if (process.env.SLICER_VERSION === "9.9.9") { console.error("no luck"); process.exit(3); }
http.createServer((q, a) => {
  if (q.headers["x-sidecar-token"] !== token) { a.statusCode = 401; return a.end(); }
  if (q.url === "/env") return a.end(JSON.stringify(process.env));
  if (q.url === "/child") {
    const child = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"]);
    return a.end(String(child.pid));
  }
  if (q.url === "/slow") return setTimeout(() => a.end("done"), 700);
  if (q.url === "/crash") process.exit(7);
  a.setHeader("content-type", "application/json");
  a.end(JSON.stringify({ apiVersion: "1.9.0", sidecarVersion: 10, nodeVersion: process.versions.node, checks: {} }));
}).listen(0, "127.0.0.1", function () {
  writeFileSync(ready + ".tmp", JSON.stringify({ port: this.address().port }));
  renameSync(ready + ".tmp", ready);
});
"""


def installed(version="2.5.4", mark=0) -> Installed:
    path = Path("C:/Program Files/OrcaSlicer/orca-slicer.exe")
    return Installed(path, version, (str(path), version, mark))


@needs_node
class TestGeneration:
    @pytest.fixture
    def make(self, tmp_path):
        script = tmp_path / "служба.mjs"
        script.write_text(textwrap.dedent(SERVICE), encoding="utf-8")
        bundle = Bundle(script, SidecarVersion(1, 9), "0" * 40)

        def build(version="2.5.4", **changed):
            facts = {"node": Path(NODE), "bundle": bundle, "presets": tmp_path / "presets", **changed}
            return Generation(tmp_path / "дані ферми", "orcaslicer", installed(version), **facts)

        return build

    async def test_its_whole_life(self, make, tmp_path, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # test_the_local_client_ignores_the_proxy
        service = make()
        await service.start()
        assert service.alive

        async with httpx.AsyncClient(trust_env=False) as stranger:
            assert (await stranger.get(f"{service.base_url}/health")).status_code == 401
        env = (await service.client.get(f"{service.base_url}/env")).json()
        assert env["ORCASLICER_PATH"] == str(installed().path)
        assert (env["SLICER_VERSION"], env["SLICER_FLAVOR"]) == ("2.5.4", "orca")
        assert env["BUNDLED_PROFILES_PATH"] == str(tmp_path / "presets" / "BBL")
        assert env["TEMP"] == env["TMPDIR"]
        assert Path(env["TEMP"]).is_relative_to(tmp_path)
        assert not [key for key in env if key.startswith(("OMP_", "PYTHON", "BAMDUDE", "DATABASE"))]

        slicer = psutil.Process(int((await service.client.get(f"{service.base_url}/child")).text))
        await service.stop()
        await service.stop()
        assert not slicer.is_running()
        assert not service.alive
        assert list((tmp_path / "дані ферми" / "run").iterdir()) == []
        with pytest.raises(httpx.ConnectError):
            await service.client.get(f"{service.base_url}/health")

    async def test_one_that_does_not_start_says_why_and_leaves_nothing(self, make, tmp_path):
        service = make("9.9.9")
        with pytest.raises(StartFailed, match="ended with code 3"):
            await service.start()
        assert "no luck" in service.tail
        assert list((tmp_path / "дані ферми" / "run").iterdir()) == []

    async def test_another_service_behind_the_port_is_refused(self, make):
        service = make(bundle=Bundle(make().bundle.path, SidecarVersion(1, 10), "0" * 40))
        with pytest.raises(StartFailed, match="health check"):
            await service.start()

    async def test_a_start_that_is_cancelled_leaves_nothing(self, make, tmp_path):
        service = make()
        starting = asyncio.create_task(service.start())
        await asyncio.sleep(0.02)
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
        assert service._process.process.poll() is not None
        assert list((tmp_path / "дані ферми" / "run").iterdir()) == []

    async def test_it_is_idle_only_after_its_last_request(self, make, monkeypatch):
        monkeypatch.setattr(generation, "GRACE_SECONDS", 0.2)
        service = make()
        await service.start()
        try:
            asked = asyncio.create_task(service.client.get(f"{service.base_url}/slow"))
            await asyncio.sleep(0.4)
            assert not service.idle
            assert (await asked).text == "done"
            assert not service.idle
            await asyncio.sleep(0.25)
            assert service.idle
        finally:
            await service.stop()

    async def test_leftovers_of_an_earlier_bamdude_go(self, tmp_path):
        old = tmp_path / "run" / "abcd1234" / "tmp"
        old.mkdir(parents=True)
        (old / "model.stl").write_bytes(b"model")
        generation.clear_leftovers(tmp_path)
        assert list((tmp_path / "run").iterdir()) == []


class StandIn:
    """A generation without a process."""

    made: list["StandIn"] = []
    fails = 0

    def __init__(self, root, kind, found, **facts):
        self.kind, self.installed, self.facts, self.bundle = kind, found, facts, facts["bundle"]
        self.client = generation.LocalClient("token")
        self.base_url, self.alive, self.exit_code, self.tail = None, False, None, "node said why"
        self.node_version = "26.15.1"
        self.stopped = 0
        StandIn.made.append(self)

    @property
    def idle(self):
        return self.client.active == 0 and time.monotonic() - self.client.last_used >= generation.GRACE_SECONDS

    async def start(self):
        await asyncio.sleep(0.01)
        if StandIn.fails:
            StandIn.fails -= 1
            raise StartFailed("no luck")
        self.alive, self.base_url = True, f"http://127.0.0.1:{len(StandIn.made)}"

    async def stop(self):
        self.stopped += 1
        self.alive = False

    def crash(self):
        self.alive, self.exit_code = False, 7


class TestRuntime:
    @pytest.fixture
    def there(self, monkeypatch, tmp_path):
        """What discovery finds; change ``there.found`` to install, update or remove the slicer."""

        class There:
            found: Installed | Missing = installed()

        StandIn.made, StandIn.fails = [], 0
        monkeypatch.setattr(discovery, "find", lambda kind: There.found)
        monkeypatch.setattr(runtime, "Generation", StandIn)
        monkeypatch.setattr(runtime._Slicer, "_node", staticmethod(lambda: Path("node.exe")))
        monkeypatch.setattr(runtime, "LOOK_SECONDS", 0.0)
        monkeypatch.setattr(runtime, "_WATCH_SECONDS", 0.01)
        monkeypatch.setattr(runtime, "RESTART_DELAYS", (0.01, 0.02))
        monkeypatch.setattr(runtime, "WAIT_SECONDS", 2.0)
        monkeypatch.setattr(generation, "GRACE_SECONDS", 0.05)
        monkeypatch.setattr(orca_presets, "installed_presets", lambda root, version: root / version)
        return There

    @pytest.fixture
    async def slicers(self, there, tmp_path):
        made = LocalSlicers(tmp_path / "slicer-local")
        yield made
        await made.shutdown()

    @staticmethod
    async def until(condition, seconds=3.0):
        async with asyncio.timeout(seconds):
            while not condition():
                await asyncio.sleep(0.005)

    async def test_a_slice_waits_for_a_starting_slicer(self, slicers):
        target = await slicers.target("orcaslicer")
        assert (target.kind, target.source, target.state) == ("orcaslicer", "installed", "ready")
        assert (target.base_url, target.version) == ("http://127.0.0.1:1", "2.5.4")
        assert "token" not in repr(target)
        service = target.service()
        assert service.installed
        assert service._client is StandIn.made[0].client
        assert (await slicers.target("orcaslicer")).base_url == target.base_url
        assert len(StandIn.made) == 1

    async def test_who_only_asks_does_not_wait_and_starts_nothing(self, slicers, there):
        target = await slicers.target("orcaslicer", wait=False)
        assert (target.state, target.base_url) == ("starting", None)
        await asyncio.sleep(0.05)
        assert StandIn.made == []
        slicers.apply({"orcaslicer"})
        target = await slicers.target("orcaslicer", wait=False)
        assert (target.state, target.base_url) == ("starting", None)
        await self.until(lambda: slicers._slicers["orcaslicer"].state == "ready")
        there.found = Missing("too_old")
        assert (await slicers.target("bambu_studio", wait=False)).state == "too_old"

    async def test_switching_off_and_on_at_once(self, slicers):
        await slicers.target("orcaslicer")
        slicers.apply(set())
        slicers.apply({"orcaslicer"})
        target = await slicers.target("orcaslicer")
        assert target.base_url == "http://127.0.0.1:2"
        await self.until(lambda: StandIn.made[0].stopped)
        assert (await slicers.target("orcaslicer")).base_url == target.base_url

    async def test_a_folder_nobody_can_close_stops_it(self, slicers, monkeypatch):
        def refuse(path):
            raise OSError("everyone may write there")

        monkeypatch.setattr(runtime, "private_folder", refuse)
        assert (await slicers.target("orcaslicer")).state == "failed"
        assert (await slicers.status("orcaslicer"))["reason"] == "folder"
        assert StandIn.made == []

    @pytest.mark.parametrize("state", ["not_found", "unsafe_location", "too_old", "unsupported_here"])
    async def test_a_slicer_that_is_not_there_is_seen_once_it_is(self, slicers, there, state):
        there.found = Missing(state)
        assert (await slicers.target("bambu_studio")).state == state
        there.found = installed()
        assert (await slicers.target("bambu_studio")).state == "ready"

    async def test_an_updated_slicer_gets_a_new_generation(self, slicers, there):
        before = await slicers.target("orcaslicer")
        old = StandIn.made[0]
        old.client.active = 1  # a slice runs on it
        there.found = installed("2.5.5", mark=1)
        after = await slicers.target("orcaslicer")
        assert (after.version, after.base_url) == ("2.5.5", "http://127.0.0.1:2")
        assert after.cache_key() != before.cache_key()
        assert StandIn.made[1].facts["presets"].name == "2.5.5"
        await asyncio.sleep(0.15)
        assert old.alive
        old.client.active = 0
        await self.until(lambda: old.stopped)

    async def test_a_retired_generation_waits_for_its_requests(self, slicers):
        await slicers.target("orcaslicer")
        service = StandIn.made[0]
        service.client.active = 1
        slicers.apply(set())  # the person chose the sidecar
        await asyncio.sleep(0.15)
        assert service.alive
        service.client.active = 0
        service.client.last_used = time.monotonic()
        await self.until(lambda: service.stopped)
        assert (await slicers.status("orcaslicer"))["state"] == "available"

    async def test_a_crash_is_followed_by_a_restart(self, slicers, caplog):
        await slicers.target("orcaslicer")
        with caplog.at_level(logging.INFO):
            StandIn.made[0].crash()
            await self.until(lambda: len(StandIn.made) == 2 and StandIn.made[1].alive)
        assert (await slicers.target("orcaslicer")).base_url == "http://127.0.0.1:2"
        assert (await slicers.status("orcaslicer"))["restarts"] == 1
        assert StandIn.made[0].stopped
        assert "ended with code 7" in caplog.text

    async def test_five_failures_stop_it_until_asked(self, slicers, caplog):
        StandIn.fails = 100
        assert (await slicers.target("orcaslicer")).state == "failed"
        assert len(StandIn.made) == runtime.CRASHES
        assert caplog.text.count("node said why") == 1
        assert (await slicers.target("orcaslicer")).state == "failed"
        assert len(StandIn.made) == runtime.CRASHES
        StandIn.fails = 0
        await slicers.rescan()
        assert (await slicers.target("orcaslicer")).state == "ready"

    async def test_looking_again_does_not_disturb_a_ready_one(self, slicers):
        await slicers.target("orcaslicer")
        await slicers.rescan()
        slicers.apply({"orcaslicer"})
        await asyncio.sleep(0.1)
        assert (await slicers.target("orcaslicer")).state == "ready"
        assert len(StandIn.made) == 1

    async def test_presets_are_fetched_first(self, slicers, there, monkeypatch, tmp_path):
        go, answer = asyncio.Event(), {"fails": True}

        def download(root, version, progress, cancelled):
            progress(1000)
            while not go.is_set():
                if cancelled.is_set():
                    raise orca_presets.Cancelled
                time.sleep(0.005)
            if answer["fails"]:
                raise orca_presets.PresetsFailed("offline", "no internet")
            return root / version

        monkeypatch.setattr(orca_presets, "installed_presets", lambda root, version: None)
        monkeypatch.setattr(orca_presets, "download", download)
        assert (await slicers.target("orcaslicer")).state == "presets_downloading"
        await self.until(lambda: slicers._slicers["orcaslicer"].downloaded == 1000)
        assert (await slicers.status("orcaslicer"))["downloaded_bytes"] == 1000
        go.set()
        await self.until(lambda: slicers._slicers["orcaslicer"].state == "presets_failed")
        assert (await slicers.status("orcaslicer"))["reason"] == "offline"
        assert StandIn.made == []
        answer["fails"] = False
        await slicers.rescan()
        await self.until(lambda: slicers._slicers["orcaslicer"].state == "ready")

    async def test_a_stop_during_the_download_ends_it(self, slicers, monkeypatch):
        ended = []

        def download(root, version, progress, cancelled):
            cancelled.wait(3)
            ended.append(cancelled.is_set())
            raise orca_presets.Cancelled

        monkeypatch.setattr(orca_presets, "installed_presets", lambda root, version: None)
        monkeypatch.setattr(orca_presets, "download", download)
        await slicers.target("orcaslicer")
        slicers.apply(set())
        await self.until(lambda: ended)
        assert ended == [True]

    async def test_bambu_studio_needs_no_download(self, slicers, monkeypatch):
        monkeypatch.setattr(orca_presets, "installed_presets", lambda *_: pytest.fail("asked for presets"))
        assert (await slicers.target("bambu_studio")).state == "ready"
        assert StandIn.made[0].facts["presets"] is None

    async def test_without_our_node(self, slicers, monkeypatch):
        monkeypatch.setattr(runtime._Slicer, "_node", staticmethod(lambda: None))
        assert (await slicers.target("orcaslicer")).state == "runtime_missing"

    async def test_shutdown_ends_running_slices_and_starts_nothing_more(self, slicers):
        await slicers.target("orcaslicer")
        StandIn.made[0].client.active = 1
        await slicers.shutdown()
        assert StandIn.made[0].stopped
        assert (await slicers.target("orcaslicer")).base_url is None
        assert len(StandIn.made) == 1

    async def test_what_the_settings_page_reads(self, slicers, there):
        assert await slicers.status("orcaslicer") == {
            "state": "available",
            "reason": None,
            "version": "2.5.4",
            "path": str(installed().path.parent),
            "checked_version": runtime.checked_version("orcaslicer"),
            "downloaded_bytes": None,
            "restarts": 0,
            "sidecar_version": None,
            "sidecar_node_version": None,
            "sidecar_commit": None,
        }
        assert StandIn.made == []  # looking starts nothing
        await slicers.target("bambu_studio")
        running = await slicers.status("bambu_studio")
        assert running["sidecar_version"] == str(verified_bundle().sidecar_version)
        assert running["sidecar_node_version"] == "26.15.1"
        assert running["sidecar_commit"] == verified_bundle().commit
        there.found = Missing("not_found")
        assert (await slicers.status("orcaslicer"))["state"] == "not_found"


async def test_the_checked_versions_are_the_sidecars_pins():
    compose = (Path(__file__).resolve().parents[3] / "slicer-api" / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"ORCA_VERSION:-{runtime.checked_version('orcaslicer')}}}" in compose
    assert f"BAMBU_VERSION:-{runtime.checked_version('bambu_studio')}}}" in compose
