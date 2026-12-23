"""Every platform the pin ships has a smoke job (part-render-node-lines-spec D8, consilium NL-R3)."""

from pathlib import Path

import yaml

from backend.app.services.render_runtime import PLATFORMS

SMOKE = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "part-render-smoke.yml"


def _smoke() -> dict:
    return yaml.safe_load(SMOKE.read_text(encoding="utf-8"))


def test_the_smoke_covers_every_pinned_platform():
    jobs = _smoke()["jobs"]
    covered = {
        row["platform"]
        for name in ("smoke", "smoke-macos", "smoke-macos-full")
        for row in jobs[name]["strategy"]["matrix"]["include"]
    }
    if "armv7" in jobs:
        covered.add("linux-armv7l")
    assert covered == set(PLATFORMS), f"missing {set(PLATFORMS) - covered}, unknown {covered - set(PLATFORMS)}"


def test_the_mac_rows_run_only_when_asked_and_do_the_same_work():
    """Owner 2026-12-23: a caller that says nothing (ci.yml, node-pin.yml) gets no Mac; macos.yml asks for them."""
    workflow = _smoke()
    jobs = workflow["jobs"]
    rows = {
        name: [row["platform"] for row in jobs[name]["strategy"]["matrix"]["include"]]
        for name in jobs
        if name != "armv7"
    }
    assert not any(platform.startswith("darwin") for platform in rows["smoke"])
    assert rows["smoke-macos"] == ["darwin-arm64"] and rows["smoke-macos-full"] == ["darwin-x64"]
    assert jobs["smoke"]["if"] == jobs["armv7"]["if"] == "inputs.macos == 'none'"
    assert jobs["smoke-macos"]["if"] == "inputs.macos != 'none'"
    assert jobs["smoke-macos-full"]["if"] == "inputs.macos == 'full'"
    assert jobs["smoke-macos"]["steps"] == jobs["smoke-macos-full"]["steps"] == jobs["smoke"]["steps"]
    assert workflow[True]["workflow_call"]["inputs"]["macos"]["default"] == "none"


def test_every_smoke_job_checks_the_platform_it_promises():
    steps = _smoke()["jobs"]["smoke"]["steps"]
    assert any("platform_key()" in step.get("run", "") and "matrix.platform" in step.get("run", "") for step in steps)
