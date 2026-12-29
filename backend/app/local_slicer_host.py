"""Runs the slicing service (one Node script) for a slicer installed on this computer. Started by worker_guardian.

The guardian starts Python modules only, and gives them the environment of our own workers: here the service gets
its own, without their one-thread limits, which would slow the slicer down.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from backend.app.services.worker_env import SINGLE_THREADED

_OURS = frozenset({*SINGLE_THREADED, "BAMDUDE_IGNORE_DOTENV", "MPLCONFIGDIR", "__PYVENV_LAUNCHER__"})


def service_environment(inherited: dict[str, str], own: dict[str, str]) -> dict[str, str]:
    names = [key for key in inherited if key.upper() not in _OURS and not key.upper().startswith("PYTHON")]
    return {**{key: inherited[key] for key in names}, **own}


def main() -> int:
    bootstrap = json.loads(sys.stdin.buffer.readline())
    return subprocess.run(  # noqa: S603  # nosec B603 — our Node and our script, both by full path
        [bootstrap["node"], bootstrap["script"]],
        cwd=bootstrap["cwd"],
        env=service_environment(dict(os.environ), bootstrap["env"]),
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    ).returncode


if __name__ == "__main__":
    from backend.app.worker_guardian import exit_status

    raise SystemExit(exit_status(main()))
