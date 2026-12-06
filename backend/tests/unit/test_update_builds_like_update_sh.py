"""The in-app update builds the web interface the way install/update.sh does.

It ran ``npm install``, which may rewrite ``package-lock.json`` (the next
update's ``git reset`` then meets a dirty tree) and installs versions nobody
tested, and it never built the AI client packages, so after a button update
they stayed at the old version. It now runs ``npm ci`` and ``npm run build``,
then the MCP adapter's ``npm ci --ignore-scripts`` and build; a failed step is
logged and never fails the update (the bundle in ``static/`` is pre-built).

``npm run build`` — what install.sh, update.sh and this update run — does not
type-check: checking the whole frontend in one ``tsc -b`` process needs more than
the ~2 GB heap Node gives itself on a 7 GB machine (release 0.7.5, the macOS
acceptance install ran out of memory), and a farm server does not need it —
``npm run typecheck``, its CI job and the pre-commit hook do. Kept out of the
script itself, not the doors, because an older update.sh keeps running from its
own copy while it builds the new tree.
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.app.api.routes import updates


class _Process:
    def __init__(self, returncode: int, stderr: bytes = b""):
        self.returncode = returncode
        self._stderr = stderr

    async def communicate(self):
        return b"", self._stderr


def _tree(tmp_path: Path, *, mcp: bool = True) -> Path:
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "package.json").write_text("{}", encoding="utf-8")
    if mcp:
        (tmp_path / "integrations" / "mcp-adapter").mkdir(parents=True)
        (tmp_path / "integrations" / "mcp-adapter" / "package.json").write_text("{}", encoding="utf-8")
    return tmp_path


async def _update(app_dir: Path, fails: tuple = ()) -> list:
    calls: list = []

    async def create_subprocess_exec(*args, **kwargs):
        calls.append((list(args), Path(kwargs["cwd"]).name if kwargs.get("cwd") else None))
        failed = args[0] == "npm" and tuple(args[1:]) in fails
        return _Process(1 if failed else 0, b"npm ERR! lock out of date" if failed else b"")

    async def nothing(*_args, **_kwargs):
        return "disabled"

    with (
        patch.object(updates.settings, "app_dir", app_dir),
        patch.object(updates, "_find_executable", lambda name: name if name in ("git", "npm") else None),
        patch.object(updates.asyncio, "create_subprocess_exec", create_subprocess_exec),
        patch.object(updates, "_provision_render_runtime", nothing),
        patch.object(updates, "_provision_step_preview", nothing),
    ):
        await updates._perform_update("v0.7.4")
    return [(args[1:], cwd) for args, cwd in calls if args[0] == "npm"]


@pytest.mark.asyncio
async def test_the_frontend_and_the_ai_client_packages_are_built_from_the_lock(tmp_path):
    npm = await _update(_tree(tmp_path))

    assert npm == [
        (["ci"], "frontend"),
        (["run", "build"], "frontend"),
        (["ci", "--ignore-scripts"], "mcp-adapter"),
        (["run", "build"], "mcp-adapter"),
    ]
    assert updates._update_status["status"] == "complete"


@pytest.mark.asyncio
async def test_a_failed_install_stops_the_build_and_is_logged_not_fatal(tmp_path, caplog):
    npm = await _update(_tree(tmp_path), fails=(("ci",),))

    assert npm == [(["ci"], "frontend")], "nothing is built on a failed install"
    assert "npm ci in frontend failed" in caplog.text and "lock out of date" in caplog.text
    assert updates._update_status["status"] == "complete"


@pytest.mark.asyncio
async def test_a_failed_ai_client_build_only_disables_those_packages(tmp_path, caplog):
    await _update(_tree(tmp_path), fails=(("ci", "--ignore-scripts"),))

    assert "AI client package build failed" in caplog.text
    assert updates._update_status["status"] == "complete"


@pytest.mark.asyncio
async def test_a_tree_without_the_adapter_builds_the_frontend_only(tmp_path):
    npm = await _update(_tree(tmp_path, mcp=False))

    assert npm == [(["ci"], "frontend"), (["run", "build"], "frontend")]


def test_the_build_every_install_runs_does_not_type_check():
    """``npm run build`` bundles without ``tsc``; the type-check is its own script (see the docstring)."""
    package = Path(__file__).resolve().parents[3] / "frontend" / "package.json"
    scripts = json.loads(package.read_text(encoding="utf-8"))["scripts"]

    assert "tsc" not in scripts["build"]
    assert scripts["build"].startswith("vite build")
    assert scripts["build"].endswith("npm run check:baseline")  # the Safari 16 baseline still ends every build
    assert scripts["typecheck"] == "tsc -b --noEmit"
