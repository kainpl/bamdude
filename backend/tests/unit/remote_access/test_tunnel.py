"""The tunnel program under BamDude's guard: its key, its news, its ends."""

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from backend.app.services.remote_access import tunnel
from backend.app.services.remote_access.tunnel import TunnelProgram, pause_after, tunnel_available

FAKE = Path(__file__).with_name("fake_tunnel.py")
ROOT = Path(__file__).resolve().parents[4]
KEY = "a-key-nobody-else-may-see"


async def until(true, seconds: float = 60.0) -> None:
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.02)


class Stage:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.heard: list[dict] = []
        self.program = TunnelProgram(self.heard.append)

    def acts(self, *acts: str) -> None:
        (self.folder / "acts").write_text("\n".join(acts), "utf-8")

    @property
    def starts(self) -> list[dict]:
        try:
            return [json.loads(line) for line in (self.folder / "started").read_text("utf-8").splitlines()]
        except FileNotFoundError:
            return []


@pytest.fixture
async def stage(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel, "_command", lambda: [sys.executable, str(FAKE), str(tmp_path)])
    monkeypatch.setattr(tunnel, "PAUSES", (0.01,))
    stage = Stage(tmp_path)
    yield stage
    await stage.program.stop()


async def test_the_key_goes_to_the_program_and_nowhere_else(stage, caplog):
    caplog.set_level(logging.DEBUG)
    stage.acts("stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.ready)
    (start,) = stage.starts
    assert start["key"] == KEY
    assert start["arguments"] == ["--origin", "http://127.0.0.1:50123"]
    program = psutil.Process(start["pid"])
    lines = [program.cmdline(), *(parent.cmdline() for parent in program.parents()[:3])]
    assert KEY not in repr((lines, start["environment"], stage.heard, caplog.text, stage.program.tail))


async def test_what_the_program_says_is_heard_and_its_log_is_not_taken_for_it(stage):
    stage.acts("stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: len(stage.heard) == 4)
    assert [event["event"] for event in stage.heard] == ["starting", "line", "line", "line"]
    assert stage.program.ready == 1
    assert "a line of the log" in stage.program.tail


async def test_stopped_is_gone(stage):
    stage.acts("stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.ready)
    await stage.program.stop()
    assert not psutil.pid_exists(stage.starts[0]["pid"])
    assert (stage.program.ready, stage.program.exit) == (0, None)
    heard = len(stage.heard)
    await asyncio.sleep(0.2)
    assert len(stage.heard) == heard and len(stage.starts) == 1


async def test_stopped_while_it_starts_is_gone_too(stage):
    stage.acts("stay")
    await stage.program.start(KEY, 50123)
    await stage.program.stop()
    await asyncio.sleep(0.5)
    assert not [start for start in stage.starts if psutil.pid_exists(start["pid"])]


async def test_another_key_is_another_program(stage):
    stage.acts("stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.ready)
    await stage.program.start("the next key", 50124)
    await until(lambda: len(stage.starts) == 2 and stage.program.ready)
    first, second = stage.starts
    assert not psutil.pid_exists(first["pid"])
    assert (second["key"], second["arguments"][1]) == ("the next key", "http://127.0.0.1:50124")


@pytest.mark.parametrize(
    ("act", "exit"), [("1 failed", "failed"), ("1", "crashed"), ("2", "crashed"), ("0", "crashed")]
)
async def test_what_may_pass_is_tried_again(stage, act, exit):
    stage.acts(act, act, "stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.ready)
    assert [start["key"] for start in stage.starts] == [KEY] * 3
    assert [event["exit"] for event in stage.heard if event["event"] == "ended"] == [exit] * 2
    assert stage.program.exit is None


@pytest.mark.parametrize(("act", "exit"), [("3 refused", "refused"), ("64 bad_token", "misused")])
async def test_what_will_not_pass_waits_for_somebody(stage, caplog, act, exit):
    stage.acts(act, "stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.exit)
    await asyncio.sleep(0.5)
    assert (stage.program.exit, len(stage.starts)) == (exit, 1)
    assert act.split()[1] in caplog.text
    await stage.program.start("the next key", 50123)
    await until(lambda: stage.program.ready)
    assert stage.program.exit is None


def test_the_pauses_grow_and_stay():
    assert [pause_after(failures) for failures in range(1, 7)] == [1.0, 5.0, 30.0, 60.0, 60.0, 60.0]


async def test_a_program_whose_end_is_not_proven_has_no_successor(stage, monkeypatch):
    stage.acts("stay")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.ready)
    real = tunnel.PreviewProcess.stop

    def unproven(self):
        raise tunnel.PreviewError("unavailable")

    monkeypatch.setattr(tunnel.PreviewProcess, "stop", unproven)
    with pytest.raises(tunnel.PreviewError):
        await stage.program.start("the next key", 50123)
    assert len(stage.starts) == 1
    monkeypatch.setattr(tunnel.PreviewProcess, "stop", real)
    await stage.program.start("the next key", 50123)
    await until(lambda: len(stage.starts) == 2)
    assert not psutil.pid_exists(stage.starts[0]["pid"])


async def test_one_that_ends_by_itself_and_cannot_be_proven_gone_says_so(stage, monkeypatch):
    def unproven(self):
        raise tunnel.PreviewError("unavailable")

    real = tunnel.PreviewProcess.stop
    monkeypatch.setattr(tunnel.PreviewProcess, "stop", unproven)
    stage.acts("3")
    await stage.program.start(KEY, 50123)
    await until(lambda: stage.program.exit)
    assert (stage.program.exit, stage.heard[-1]) == ("unproven", {"event": "ended", "exit": "unproven"})
    monkeypatch.setattr(tunnel.PreviewProcess, "stop", real)


def test_it_does_not_outlive_bamdude(tmp_path):
    (tmp_path / "acts").write_text("stay", "utf-8")
    owner = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import asyncio, sys\n"
            "from backend.app.services.remote_access import tunnel\n"
            f"tunnel._command = lambda: [sys.executable, {str(FAKE)!r}, {str(tmp_path)!r}]\n"
            "async def main():\n"
            "    await tunnel.TunnelProgram(lambda event: None).start('key', 50123)\n"
            "    await asyncio.sleep(600)\n"
            "asyncio.run(main())\n",
        ],
        cwd=ROOT,
        env={**os.environ, "BAMDUDE_IGNORE_DOTENV": "1"},
    )
    try:
        deadline = time.monotonic() + 60
        while not (tmp_path / "started").exists() or not (tmp_path / "started").read_text("utf-8").endswith("\n"):
            assert time.monotonic() < deadline and owner.poll() is None
            time.sleep(0.05)
        program = psutil.Process(json.loads((tmp_path / "started").read_text("utf-8"))["pid"])
        tree = [program, *program.parents()]
        tree = tree[: [process.pid for process in tree].index(owner.pid)]
        assert len(tree) >= 3  # the program, its host, the guardian
    finally:
        owner.kill()
        owner.wait()
    gone, left = psutil.wait_procs(tree, timeout=5)
    assert not left


# -- the real program -------------------------------------------------------------------

installed = pytest.mark.skipif(not tunnel_available()[0], reason="bamdude-tunnel is not installed here")


@installed
def test_the_real_program_says_its_version():
    _, version = tunnel_available()
    said = subprocess.run([*tunnel._command(), "--version"], capture_output=True, text=True, check=True, timeout=30)
    assert version in said.stdout


@installed
async def test_the_real_program_refuses_a_key_that_is_none():
    heard: list[dict] = []
    program = TunnelProgram(heard.append)
    try:
        await program.start("not a key", 50123)
        await until(lambda: program.exit)
        assert program.exit == "misused"
        assert [event for event in heard if event["event"] == "failed"][0]["code"] == "bad_token"
    finally:
        await program.stop()


def test_a_computer_without_the_program_says_so(monkeypatch):
    monkeypatch.setitem(sys.modules, "bamdude_tunnel", None)
    assert tunnel_available() == (False, "missing")
