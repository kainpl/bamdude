"""Runs the tunnel program and gives it its key. Started by worker_guardian, which starts Python modules only.

The program ends when its input closes, so it does not outlive this process either.
"""

from __future__ import annotations

import json
import subprocess
import sys


def main() -> int:
    bootstrap = json.loads(sys.stdin.buffer.readline())
    program = subprocess.Popen(  # noqa: S603  # nosec B603 — our own program, by its full path
        bootstrap["command"],
        stdin=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        program.stdin.write(bootstrap["key"].encode() + b"\n")
        program.stdin.flush()
    except OSError:
        pass  # it has ended already, and its exit code says why
    return program.wait()


if __name__ == "__main__":
    from backend.app.worker_guardian import exit_status

    raise SystemExit(exit_status(main()))
