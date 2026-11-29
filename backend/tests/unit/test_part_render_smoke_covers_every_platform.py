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
        row["platform"] for name in ("smoke", "smoke-macos") for row in jobs[name]["strategy"]["matrix"]["include"]
    }
    if "armv7" in jobs:
        covered.add("linux-armv7l")
    assert covered == set(PLATFORMS), f"missing {set(PLATFORMS) - covered}, unknown {covered - set(PLATFORMS)}"


def test_every_run_keeps_apple_silicon_and_intel_mac_is_the_full_tier_only():
    """Owner 2026-11-29: darwin-arm64 in every run; Intel Mac on the full tier (a push to dev/main, a PR touching
    the pin or the runtime, a dispatch asking for it — ci.yml's macos-tier; node-pin.yml passes nothing: full)."""
    workflow = _smoke()
    jobs = workflow["jobs"]
    assert "darwin-arm64" in {row["platform"] for row in jobs["smoke"]["strategy"]["matrix"]["include"]}
    assert [row["platform"] for row in jobs["smoke-macos"]["strategy"]["matrix"]["include"]] == ["darwin-x64"]
    assert jobs["smoke-macos"]["if"] == "inputs.macos != 'core'"
    assert jobs["smoke-macos"]["steps"] == jobs["smoke"]["steps"]
    assert workflow[True]["workflow_call"]["inputs"]["macos"]["default"] == "full"


def test_every_smoke_job_checks_the_platform_it_promises():
    steps = _smoke()["jobs"]["smoke"]["steps"]
    assert any("platform_key()" in step.get("run", "") and "matrix.platform" in step.get("run", "") for step in steps)
