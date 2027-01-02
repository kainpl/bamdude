"""One Node.js line builds and tests the web interface, wherever that happens.

CI, the Docker image and the Windows installer stood on Node.js 22 while install.sh put 26 on a server and built the web
interface there. Node.js 26 has a localStorage of its own, every frontend test failed on it, and CI stayed green. The
floor (``engines``, update.sh) is another thing and stays lower: test_update_script_node_version.py. So is the Node.js
part thumbnails render with: scripts/pin_render_runtime.py moves it by itself.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _server_line() -> str:
    found = set(re.findall(r"nodesource\.com/setup_(\d+)\.x", _read(ROOT / "install" / "install.sh")))
    assert len(found) == 1, f"install.sh names one Node.js line, not {sorted(found)}"
    return found.pop()


def test_every_workflow_sets_up_the_servers_line():
    named = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        text = _read(path)
        set_up = re.findall(r"^\s*node-version:\s*(.+?)\s*$", text, re.M)
        assert len(set_up) == len(re.findall(r"uses:\s*actions/setup-node@", text)), f"{path.name}: no version named"
        line = re.findall(r"^\s*NODE_VERSION:\s*(.+?)\s*$", text, re.M)
        for version in set_up:
            (found,) = line if "env.NODE_VERSION" in version else [version]
            named[path.name] = found.strip("'\"")
    assert {"ci.yml", "security.yml", "windows-installer.yml"} <= set(named)
    assert named == dict.fromkeys(named, _server_line())


def test_every_image_builds_on_the_servers_line():
    for name in ("Dockerfile", "Dockerfile.test"):
        found = re.findall(r"^FROM node:(\S+)", _read(ROOT / name), re.M)
        assert found, f"{name} builds no web interface"
        assert {tag.partition("-")[0] for tag in found} == {_server_line()}, (name, found)
