"""Small local process owner; no worker receives bootstrap before containment."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import psutil

from backend.app.services.part_render_tree import launch_arg
from backend.app.services.preview_protocol import LOG_BYTES, PreviewError, encode
from backend.app.services.worker_containment import WorkerContainment, contained_interpreter
from backend.app.services.worker_env import worker_environment
from backend.app.services.worker_process import descendants, descendants_reaped, kill_owned_group


class SpawnUnproven(PreviewError):
    """The guardian was started, its start failed, and the cleanup could not prove its tree gone.

    A PreviewError("unavailable"), so every existing caller sees what it always saw; one that keeps proof
    of what it spawned (part render, plan E3, R20) tells it apart from a start that failed cleanly."""

    def __init__(self, pid: int) -> None:
        super().__init__("unavailable")
        self.pid = pid


class PreviewProcess:
    def __init__(
        self,
        module: str,
        bootstrap: dict,
        cache: Path,
        *,
        on_spawn: Callable[[int], None] | None = None,
        launch_token: str | None = None,
        job_memory_limit: int | None = None,
        on_line: Callable[[bytes], None] | None = None,
    ):
        """``on_line`` gets every line of the output as it comes, on the reader's thread; it must not raise."""
        # No .env, database URL, API credentials or NATS token in renderer env. The base interpreter in a
        # Windows venv: the redirector's own child could run before the Job attach (contained_interpreter).
        interpreter, env = contained_interpreter(worker_environment(cache))
        self.tail = bytearray()
        self._on_line = on_line
        self.process = subprocess.Popen(
            # the launch's token on the command line: how a guardian whose record never reached the disk is
            # found after its parent died (part_render_tree, consilium r2 R2.1)
            [
                interpreter,
                "-m",
                "backend.app.worker_guardian",
                *([launch_arg(launch_token)] if launch_token else []),
            ],
            cwd=Path(__file__).resolve().parents[3],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.containment = None
        try:
            self.containment = WorkerContainment.attach(self.process.pid, job_memory_limit=job_memory_limit)
            if on_spawn is not None:
                on_spawn(self.process.pid)  # the guardian has no bootstrap yet, so it has spawned nothing
            self.reader = threading.Thread(target=self._drain, daemon=True)
            self.reader.start()
            self.process.stdin.write(encode({"module": module, **bootstrap}) + b"\n")
            self.process.stdin.flush()
        except BaseException:
            try:
                self.stop()
            except Exception as unproven:
                raise SpawnUnproven(self.process.pid) from unproven  # consilium E3.2-R1
            raise

    def _drain(self):
        rest = b""
        while block := self.process.stdout.read1(4096):
            self.tail.extend(block)
            if len(self.tail) > LOG_BYTES:
                del self.tail[:-LOG_BYTES]
            if self._on_line is not None:
                *lines, rest = (rest[-LOG_BYTES:] + block).split(b"\n")
                for line in lines:
                    self._on_line(line)

    def rss(self) -> int:
        try:
            process = psutil.Process(self.process.pid)
            children = process.children(recursive=True)
            return sum(p.memory_info().rss for p in [process, *children] if p.is_running())
        except psutil.NoSuchProcess:
            return 0

    def send(self, payload: dict) -> None:
        if self.process.poll() is not None or self.process.stdin is None:
            raise PreviewError("unavailable")
        self.process.stdin.write(encode(payload) + b"\n")
        self.process.stdin.flush()

    def stop(self):
        process = self.process
        children = descendants(process.pid)
        guardian_was_running = process.poll() is None
        if process.stdin:
            process.stdin.close()  # EOF guardian kills even detached grandchildren
        if process.poll() is None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                if os.name != "nt":
                    kill_owned_group(process.pid)
                elif self.containment:
                    self.containment.close()
                else:
                    process.kill()
                process.wait(timeout=5)
        if self.containment:
            self.containment.close()
        if os.name != "nt":
            # The guardian kills its whole session on EOF, including itself.
            # Once that SIGKILL exit and the observed children are reaped, a
            # second killpg can address a recycled group ID (EPERM on macOS).
            # A normally exited or crashed guardian still needs the backstop.
            if not (guardian_was_running and process.returncode == -signal.SIGKILL and descendants_reaped(children)):
                kill_owned_group(process.pid)
        if not descendants_reaped(children):
            raise PreviewError("unavailable")  # no replacement while ownership is uncertain
        if hasattr(self, "reader"):
            self.reader.join(timeout=5)
            if self.reader.is_alive():
                raise PreviewError("unavailable")
        if process.stdout:
            process.stdout.close()
