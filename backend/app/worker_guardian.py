"""Independent parent-death watcher for allowlisted local workers.

The owner keeps stdin open. EOF kills this POSIX process group (including the
native-hung child); on Windows the owner also holds a kill-on-close Job Object.
Bootstrap is withheld until containment has been attached by the owner.
"""

import base64
import binascii
import json
import os
import signal
import subprocess
import sys
import threading

_PREVIEW_MODULES = {
    "backend.app.preview_service",
    "backend.app.preview_render",
    "backend.app.services.step_thumbnail",
    "backend.app.analysis_service",
    "backend.app.analysis_child",
    "backend.app.library_file_service",
    "backend.app.part_render_service",
    "backend.app.part_render",
    "backend.app.assembly_service",
    "backend.app.assembly_child",
    "backend.app.local_slicer_host",
    "backend.app.tunnel_host",
}
_CAMERA_MODULE = "backend.app.camera_worker"
# the workers whose guardian records them before their bootstrap, and under what name
_RECORDED = {"backend.app.part_render": "child", "backend.app.part_render_service": "service"}
_PREVIEW_BOOTSTRAP_LIMIT = 16384
_CAMERA_BOOTSTRAP_LIMIT = 65536


def exit_status(code: int) -> int:
    """The child's exit code as this guardian's own, so the owner reads the child's. On Windows an NTSTATUS above
    2**31 (0xC0000005) overflows SystemExit's C long and came out as 0xFFFFFFFF: its signed twin exits with the
    same DWORD. On POSIX a child killed by a signal (-N) exits as the shell's 128 + N, not as 256 - N."""
    if os.name == "nt" and code >= 2**31:
        return code - 2**32
    if os.name != "nt" and code < 0:
        return 128 - code
    return code


def _child_bootstrap(line: bytes) -> tuple[str, bytes]:
    """Decode only the two known wire formats, without importing any worker."""
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("invalid worker bootstrap")
    module = data.pop("module")
    if module in _PREVIEW_MODULES:
        if len(line) > _PREVIEW_BOOTSTRAP_LIMIT:
            raise ValueError("preview bootstrap too large")
        return module, json.dumps(data).encode() + b"\n"
    if module == _CAMERA_MODULE:
        if set(data) != {"camera_frame"} or not isinstance(data["camera_frame"], str):
            raise ValueError("invalid camera bootstrap envelope")
        try:
            frame = base64.b64decode(data["camera_frame"], validate=True)
        except binascii.Error as exc:
            raise ValueError("invalid camera bootstrap frame") from exc
        if len(frame) < 4 or len(frame) > _CAMERA_BOOTSTRAP_LIMIT + 4:
            raise ValueError("camera bootstrap size")
        if int.from_bytes(frame[:4], "big") != len(frame) - 4:
            raise ValueError("camera bootstrap length")
        return module, frame
    raise ValueError("worker module is not allowed")


def main():
    bootstrap = bytearray()
    while len(bootstrap) <= 98304 and not bootstrap.endswith(b"\n"):
        block = os.read(0, 1)
        if not block:
            return 2
        bootstrap.extend(block)
    if len(bootstrap) > 98304 or not bootstrap.endswith(b"\n"):
        return 2
    try:
        module, child_bootstrap = _child_bootstrap(bytes(bootstrap))
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return 2
    records = name = None
    tag: list[str] = []
    if module in _RECORDED:
        # plan E3, R12: the parent writes the record, before the child has its bootstrap -- part_render in its
        # attempt directory, the part-render worker in its generation (consilium E3-I-R1). Lazy import: every
        # other worker keeps a guardian that imports nothing of the app.
        from pathlib import Path

        from backend.app.services.part_render_tree import launch, launch_arg, record

        boot = json.loads(child_bootstrap)
        name = _RECORDED[module]
        records = Path(boot["root"]) if name == "child" else Path(boot["staging"]).parent
        try:
            token = launch(records, name)
        except (OSError, ValueError):
            return 2
        tag = [launch_arg(token)]  # how the child is found without its record (consilium r2, R2.1)
    child = subprocess.Popen(
        [sys.executable, "-m", module, *(tag if records is not None else [])],
        stdin=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if records is not None:
        try:
            record(records / f"{name}.pid", child.pid)
        except Exception:
            child.kill()  # unrecorded and still waiting for its bootstrap: it never ran
            child.wait()
            return 2

    def owner_died():
        while chunk := os.read(0, 4096):
            if module == "backend.app.analysis_child":
                try:
                    child.stdin.write(chunk)
                    child.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
        if os.name != "nt":
            os.killpg(os.getpgrp(), signal.SIGKILL)
        else:
            child.kill()  # main Job Object is the tree backstop

    child.stdin.write(child_bootstrap)
    child.stdin.flush()
    if module != "backend.app.analysis_child":
        child.stdin.close()
    threading.Thread(target=owner_died, daemon=True).start()
    return exit_status(child.wait())


if __name__ == "__main__":
    raise SystemExit(main())
