"""macOS is tested only when a person asks for it, and its result holds no release (owner, 2026-12-23).

It is not a target platform, and GitHub's Mac runners often never come: a job cancelled for want of one made the CI run
red, and the release gate refuses a red run. The Mac rows live in macos.yml, a manual dispatch; the gate reads ci.yml.
"""

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
NAMES = sorted(path.name for path in WORKFLOWS.glob("*.yml"))
# The value an input has when its caller says nothing, for the two switches a Mac job may hang on.
ASKED_ONLY = {"inputs.macos != 'none'", "inputs.macos == 'full'"}


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _triggers(name: str) -> set[str]:
    on = _load(name)[True]  # YAML 1.1 reads a bare `on` as True
    return {on} if isinstance(on, str) else set(on)


def _on_a_mac(job: dict, inputs: dict) -> bool:
    """Whether a job, called with ``inputs``, has a row on a Mac runner."""
    where = [str(job.get("runs-on", "")), str(job.get("strategy", {}).get("matrix", ""))]
    if "inputs.os" in where[0]:
        where.append(inputs["os"])
    return any("macos" in text for text in where)


def _mac_jobs(name: str, given: dict | None = None) -> list[str]:
    """The jobs of a workflow that a run of it puts on a Mac, reusable workflows followed with what they are given."""
    workflow = _load(name)
    call = (workflow[True].get("workflow_call") or {}) if isinstance(workflow[True], dict) else {}
    inputs = {key: spec.get("default") for key, spec in call.get("inputs", {}).items()} | (given or {})
    found = []
    for key, job in workflow["jobs"].items():
        uses = str(job.get("uses", ""))
        if uses.startswith("./.github/workflows/"):
            found += [f"{key} / {inner}" for inner in _mac_jobs(Path(uses).name, job.get("with"))]
        elif _on_a_mac(job, inputs) and not (job.get("if") in ASKED_ONLY and inputs.get("macos") == "none"):
            found.append(key)
    return found


@pytest.mark.parametrize("name", [n for n in NAMES if _triggers(n) - {"workflow_dispatch", "workflow_call"}])
def test_nothing_that_starts_by_itself_asks_for_a_mac(name):
    assert _mac_jobs(name) == []


def test_the_walk_sees_a_mac_where_there_is_one():
    # the guard above proves nothing if the walk is blind
    assert _mac_jobs("macos.yml") == [
        "print-analysis-smoke / smoke",
        "part-render-smoke / smoke-macos",
        "part-render-smoke / smoke-macos-full",
        "step-preview-smoke / smoke-macos",
        "step-preview-smoke / smoke-macos-full",
    ]
    assert _mac_jobs("part-render-acceptance.yml") == ["launchd"]


def test_the_mac_run_is_a_manual_dispatch_with_a_choice_of_rows():
    workflow = _load("macos.yml")
    assert _triggers("macos.yml") == {"workflow_dispatch"}
    rows = workflow[True]["workflow_dispatch"]["inputs"]["rows"]
    assert rows["options"] == ["core", "full"] and rows["default"] == "core"
    for name in ("part-render-smoke", "step-preview-smoke"):
        assert workflow["jobs"][name]["with"]["macos"] == "${{ inputs.rows }}"


def test_the_release_gate_reads_the_ci_workflow_alone():
    steps = _load("require-green-ci.yml")["jobs"]["gate"]["steps"]
    runs = "\n".join(step.get("run", "") for step in steps)
    assert "actions/workflows/ci.yml/runs" in runs and runs.count("actions/workflows/") == 1
