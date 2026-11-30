"""How much of macOS a CI run tests is decided in one place, ci.yml's macos-tier (owner, 2026-11-29).

Every run tests Apple Silicon at the CI's Python; the rest of macOS — Intel and Python 3.13 / 3.14 — runs on a
push to dev/main (the gate a release tag waits for), on a PR whose files can break it, and on a dispatch with
macos=full. When the decision cannot be made (an unknown event, the PR's file list unreadable) it is full.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _ci() -> dict:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


def _decide(tmp_path, event: str, asked: str = "") -> str:
    script = tmp_path / "decide.sh"
    script.write_bytes(_ci()["jobs"]["macos-tier"]["steps"][0]["run"].encode("utf-8"))
    # A file of its own per decision: the step appends to $GITHUB_OUTPUT, as the runner's own file.
    output = tmp_path / f"out-{event}-{asked or 'none'}"
    # A gh that cannot read anything comes first: a PR's file list unreadable must mean full.
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fake / "gh").chmod(0o755)
    env = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "EVENT": event,
        "ASKED": asked,
        "PR": "1",
        "REPO": "nobody/nothing",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    subprocess.run([shutil.which("bash"), str(script)], env=env, check=True, capture_output=True)
    return output.read_text(encoding="utf-8").strip()


def test_both_smoke_workflows_take_the_tier_from_the_one_decision():
    jobs = _ci()["jobs"]
    for name in ("step-preview-smoke", "part-render-smoke"):
        assert "macos-tier" in jobs[name]["needs"]
        assert jobs[name]["with"]["macos"] == "${{ needs.macos-tier.outputs.tier }}"


def test_a_dispatch_runs_apple_silicon_unless_it_asks_for_every_row():
    macos = _ci()[True]["workflow_dispatch"]["inputs"]["macos"]
    assert macos["options"] == ["core", "full"] and macos["default"] == "core"


@pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash"),
    reason="the step runs on ubuntu; a Windows bash on PATH may be WSL's",
)
def test_the_decision_for_each_event(tmp_path):
    assert _decide(tmp_path, "push") == "tier=full"
    assert _decide(tmp_path, "workflow_dispatch", "core") == "tier=core"
    assert _decide(tmp_path, "workflow_dispatch", "full") == "tier=full"
    assert _decide(tmp_path, "pull_request") == "tier=full"  # file list unreadable here
    assert _decide(tmp_path, "schedule") == "tier=full"


def test_every_pin_and_runtime_file_that_exists_makes_a_pr_full():
    pattern = re.compile(_ci()["jobs"]["macos-tier"]["steps"][0]["env"]["FULL_PATHS"])
    must = [
        "requirements.txt",
        "requirements.lock",
        "requirements-dev.txt",
        "backend/app/data/step_runtime_manifest.json",
        "backend/app/data/step_runtime_closure.json",
        "backend/app/data/render_runtime.json",
        "backend/app/step_runtime.py",
        "backend/app/services/render_runtime.py",
        "scripts/pin_step_runtime.py",
        "scripts/pin_render_runtime.py",
        ".github/workflows/step-preview-smoke.yml",
        ".github/workflows/part-render-smoke.yml",
    ]
    for path in must:
        assert (ROOT / path).exists(), f"{path} is gone — update the list and FULL_PATHS"
        assert pattern.search(path), path
    for path in ("backend/app/main.py", "frontend/src/pages/SettingsPage.tsx", "docs/requirements.txt"):
        assert not pattern.search(path), path
