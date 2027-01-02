"""Stands in for the tunnel program: the same contract, and what it does is said in a file beside it.

``python fake_tunnel.py <folder> <program's own arguments>``. ``<folder>/acts`` holds one act a line, one for every
start, the last one for every further start: ``stay``, or the exit code to end with (``1 failed`` also says why).
"""

import json
import os
import sys
from pathlib import Path


def say(**event) -> None:
    print(json.dumps(event), flush=True)


def main() -> int:
    folder, arguments = Path(sys.argv[1]), sys.argv[2:]
    key = sys.stdin.buffer.readline().decode().strip()
    started = folder / "started"
    with started.open("a", encoding="utf-8") as file:
        said = {"pid": os.getpid(), "key": key, "arguments": arguments, "environment": dict(os.environ)}
        file.write(json.dumps(said) + "\n")
    acts = (folder / "acts").read_text("utf-8").splitlines()
    turn = len(started.read_text("utf-8").splitlines())
    act = acts[min(turn, len(acts)) - 1]
    say(event="starting", version="2026.12.2.1", cloudflared="2026.12.2")
    print(json.dumps({"level": "info", "event": "line", "message": "a line of the log"}), file=sys.stderr, flush=True)
    if act == "stay":
        say(event="line", index=0, up=True, location="waw01", protocol="quic", ready=1)
        say(event="line", index=1, up=True, location="fra03", protocol="quic", ready=2)
        say(event="line", index=0, up=False, location="waw01", protocol="quic", ready=1)
        sys.stdin.buffer.read()
        return 0
    code, _, why = act.partition(" ")
    if why:
        say(event="failed", code=why, message="words of the program")
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
