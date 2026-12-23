"""Every bundle key of the STEP-preview catalog has a smoke row that checks it (spec §9, plan A7): the runner it
promises, the Python it names, the requires_cad lane run strictly, and the armv7 job deciding without a download."""

from pathlib import Path

import yaml

from backend.app import step_runtime

ROOT = Path(__file__).resolve().parents[3]
SMOKE = ROOT / ".github" / "workflows" / "step-preview-smoke.yml"


def _jobs() -> dict:
    return yaml.safe_load(SMOKE.read_text(encoding="utf-8"))["jobs"]


def _runs(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def _rows() -> list[dict]:
    """Every row: the job every run has, and the macOS jobs (run only when asked)."""
    jobs = _jobs()
    names = ("smoke", "smoke-macos", "smoke-macos-full")
    return [row for name in names for row in jobs[name]["strategy"]["matrix"]["include"]]


def test_every_catalog_key_has_exactly_one_row():
    keys = [a["key"] for a in step_runtime.load_catalog().manifest["artifacts"] if a["key"]]
    rows = [row["key"] for row in _rows()]
    assert sorted(rows) == sorted(keys)


def test_a_row_runs_the_python_its_key_names():
    for row in _rows():
        major, minor = row["python"].split(".")
        assert row["key"].endswith(f"-cp{major}{minor}"), row


def test_the_mac_rows_run_only_when_asked_and_do_the_same_work():
    """Owner 2026-12-23: a caller that says nothing (ci.yml) gets no Mac; macos.yml asks for core or full."""
    jobs = _jobs()
    keys = {name: [r["key"] for r in jobs[name]["strategy"]["matrix"]["include"]] for name in jobs if name != "armv7"}
    assert not any(key.startswith("darwin-") for key in keys["smoke"])
    assert keys["smoke-macos"] == ["darwin-arm64-cp312"]
    assert keys["smoke-macos-full"] and all(key.startswith("darwin-") for key in keys["smoke-macos-full"])
    assert jobs["smoke"]["if"] == jobs["armv7"]["if"] == "inputs.macos == 'none'"
    assert jobs["smoke-macos"]["if"] == "inputs.macos != 'none'"
    assert jobs["smoke-macos-full"]["if"] == "inputs.macos == 'full'"
    # One definition of a row's work: the macOS jobs run the very steps and environment of the other.
    for name in ("smoke-macos", "smoke-macos-full"):
        assert jobs[name]["steps"] == jobs["smoke"]["steps"] and jobs[name]["env"] == jobs["smoke"]["env"]
    inputs = yaml.safe_load(SMOKE.read_text(encoding="utf-8"))[True]["workflow_call"]["inputs"]
    assert inputs["macos"]["default"] == "none"


def test_every_row_checks_the_key_it_promises_and_runs_the_lane_strictly():
    job = _jobs()["smoke"]
    runs = _runs(job)
    assert "step_runtime select" in runs and "matrix.key" in runs
    assert "-m requires_cad" in runs and job["env"]["BAMDUDE_REQUIRE_CAD"] == "1"
    assert "step_runtime verify" in runs and "step_render_probe" in runs


def test_the_armv7_job_decides_without_a_network_and_renders_an_stl():
    job = _jobs()["armv7"]
    runs = _runs(job)
    assert "--network none" in runs and "linux/arm/v7" in runs
    assert (
        "step_preview_armv7_smoke.sh" in runs and "step_preview_armv7_stl_smoke.sh" in runs
    )  # app/STL, not only exit 3
    for script in ("step_preview_armv7_smoke.sh", "step_preview_armv7_stl_smoke.sh"):
        assert (ROOT / "scripts" / "ci" / script).is_file()


def test_the_scheduled_pin_check_can_write_nothing():
    check = yaml.safe_load((ROOT / ".github" / "workflows" / "step-preview-pin-check.yml").read_text(encoding="utf-8"))
    assert check["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in check["jobs"].values())
    runs = "\n".join(step.get("run", "") for job in check["jobs"].values() for step in job["steps"])
    assert "pin_step_runtime.py --upstream" in runs
    for verb in ("git push", "gh pr", "gh issue", "git commit"):
        assert verb not in runs
