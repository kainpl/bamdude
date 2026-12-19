"""MCP ``bamdude_get_system_health`` reads the worker group through the registry (worker group spec §4): every
member with a health of its own, in start order, the camera last; the broker carries its supervision state."""

from dataclasses import replace

import pytest

from backend.app.mcp_server.contracts import DiagnosticAccess
from backend.app.services import camera_runtime, worker_group
from backend.app.services.farm_diagnostics import health as mcp_health
from backend.app.services.worker_group import MEMBERS, START_ORDER

READY = {"state": "ready", "reason": None}


def access() -> DiagnosticAccess:
    return DiagnosticAccess(
        key_id=1,
        owner_id=1,
        permissions=frozenset({"system:read"}),
        is_admin=False,
        printer_ids=None,
        logs_allowed=False,
        epoch=1,
    )


@pytest.fixture
def members(monkeypatch):
    """Every member reports ready unless the test says otherwise; the camera too."""
    fakes = {name: replace(member, health=(lambda **_: dict(READY))) for name, member in MEMBERS.items()}
    fakes = {name: (replace(m, health=None) if MEMBERS[name].health is None else m) for name, m in fakes.items()}
    monkeypatch.setattr(worker_group, "MEMBERS", fakes)
    monkeypatch.setattr(camera_runtime, "camera_runtime_health", lambda: dict(READY))
    return fakes


def answer(monkeypatch, members, name, raw):
    members[name] = replace(members[name], health=lambda **_: raw)


async def components():
    result = await mcp_health.system_health(access(), None, "r1")
    return result, result.data["components"]


async def test_mcp_lists_every_group_member(members, monkeypatch):
    _, found = await components()
    assert list(found) == [name for name in START_ORDER if MEMBERS[name].health is not None] + ["camera"]
    assert {"broker", "assembly"} <= set(found)
    extra = replace(members["analysis"], name="spare")
    monkeypatch.setattr(worker_group, "START_ORDER", (*START_ORDER, "spare"))
    members["spare"] = extra
    _, found = await components()
    assert "spare" in found and list(found)[-1] == "camera"


async def test_mcp_health_reads_through_the_group(members):
    worker_group.group._overlaid = {"analysis"}
    _, found = await components()
    assert found["analysis"]["reason"] == "broker_restarting"
    assert found["analysis"]["coverage"]["complete"] is True


@pytest.mark.parametrize("reason", ["runtime_failed", "runtime_provisioning", "broker_disconnected"])
async def test_mcp_knows_part_render_node_reasons(members, monkeypatch, reason):
    answer(monkeypatch, members, "part_render", {"state": "unavailable", "reason": reason})
    _, found = await components()
    assert found["part_render"]["reason"] == reason


async def test_mcp_broker_component_carries_restarts_and_blocked(members):
    group = worker_group.group
    group.restarts, group.blocked = 2, {"assembly"}
    result, found = await components()
    broker = found["broker"]
    assert broker["restarts"] == 2 and broker["blocked"] == ["assembly"]
    assert broker["coverage"]["complete"] is True
    steps = [
        step
        for finding in result.findings
        if finding.evidence_ids == ["worker:broker"]
        for step in finding.next_steps
        if step.ui_link == "/system" and step.explanation.startswith("Restart BamDude")
    ]
    assert steps, "a blocked member is a finding on the broker that sends the reader to the Information page"


def broker_steps(result):
    return [
        step for finding in result.findings if finding.evidence_ids == ["worker:broker"] for step in finding.next_steps
    ]


async def test_mcp_broker_that_needs_a_restart_says_so(members):
    worker_group.group.broker_blocked = True
    result, found = await components()
    assert found["broker"]["reason"] == "restart_blocked"
    assert any(
        step.ui_link == "/system" and step.explanation.startswith("Restart BamDude") for step in broker_steps(result)
    )


async def test_mcp_broker_that_needs_recovery_sends_to_the_guide_not_a_restart(members):
    """A restart alone meets the same refusal: the step is the recovery guide (review r1, M2)."""
    worker_group.group.recovery_required = True
    result, found = await components()
    assert found["broker"]["reason"] == "recovery_required"
    steps = broker_steps(result)
    assert steps and all(not step.explanation.startswith("Restart BamDude") for step in steps)
    assert any(step.ui_link == "/system" and "recovery guide" in step.explanation for step in steps)


@pytest.mark.parametrize(
    "raw",
    [
        {"state": "ready", "reason": None, "restarts": "two", "blocked": []},
        {"state": "ready", "reason": None, "restarts": 0, "blocked": ["SECRET path"]},
        {"state": "ready", "reason": None, "restarts": 0},
    ],
)
async def test_mcp_broker_supervision_unreadable(members, monkeypatch, raw):
    monkeypatch.setattr(worker_group.group, "member_health", lambda name, **kwargs: raw)
    _, found = await components()
    assert found["broker"]["coverage"]["complete"] is False
    assert "broker_supervision_unreadable" in found["broker"]["coverage"]["missing"]
    assert "SECRET" not in str(found)
