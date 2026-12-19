"""Allowlisted cached runtime health, without diagnostic scans or provisioning."""

import platform
import time
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field

from backend.app.core.config import APP_VERSION
from backend.app.mcp_server.contracts import Coverage, EmptyInput
from backend.app.services.farm_diagnostics.access import RECOVERY_READ, require
from backend.app.services.farm_diagnostics.contracts import Evidence, Finding, NextStep, ReadResult

_STATES = {"ready", "unavailable", "starting", "stopped", "stopping", "recovering", "degraded"}
_REASONS = {
    "not_started",
    "stopped",
    "starting",
    "startup_failed",
    "worker_restarting",
    "worker_unavailable",
    "worker_lost",
    "circuit_open",
    "ownership_uncertain",
    "recovery_required",
    "staging_full",
    "no_runtime",
    "bundle_missing",
    "bundle_mismatch",
    "runtime_missing",
    "broker_unavailable",
    "transport_unavailable",
    # the worker group (worker group spec §4): a member held by the restart cycle or blocked by an unproven stop
    "broker_restarting",
    "broker_restart_blocked",
    "broker_disconnected",
    # part render's Node
    "runtime_failed",
    "runtime_provisioning",
    # the broker's own supervision
    "restarting",
    "restart_paused",
    "restart_blocked",
    "disconnected",
}
#: Read from the cache alone: MCP never opens a manifest or probes a runtime.
_HEALTH_ARGUMENTS = {"part_render": {"cached_only": True}}
_RESTART_BAMDUDE = NextStep(
    action_kind="open_ui",
    explanation="Restart BamDude; the Information page shows which service stopped.",
    ui_link="/system",
)
#: A broker refused with RecoveryRequired: a restart alone meets the same refusal (review r1, M2).
_RECOVER_BROKER = NextStep(
    action_kind="open_ui",
    explanation=(
        "Stop BamDude, check that no earlier copy or its worker processes still run, then follow the local "
        "worker broker recovery guide linked from the Information page; a restart alone meets the same refusal."
    ),
    ui_link="/system",
)


class ComponentHealth(EmptyInput):
    state: Literal["ready", "unavailable", "starting", "stopped", "stopping", "recovering", "degraded", "unknown"]
    reason: str | None = None
    observed_at: datetime | None = None
    coverage: Coverage = Field(default_factory=Coverage)


def safe_health(value) -> ComponentHealth:
    raw = value.model_dump() if hasattr(value, "model_dump") else value
    state, reason = raw.get("state"), raw.get("reason")
    missing = []
    if state not in _STATES:
        state = "unknown"
        missing.append("unknown_worker_state")
    if reason is not None and reason not in _REASONS:
        reason = "unknown_reason"
        missing.append("worker_reason_not_allowlisted")
    return ComponentHealth(state=state, reason=reason, coverage=Coverage(complete=not missing, missing=missing))


class BrokerComponentHealth(ComponentHealth):
    """The broker with its supervision: how often the group restarted, and which members wait for a restart of
    BamDude. ``None`` when the answer could not be read -- unknown, never zero."""

    restarts: int | None = None
    blocked: list[str] | None = None


def safe_broker_health(value, members) -> BrokerComponentHealth:
    raw = value.model_dump() if hasattr(value, "model_dump") else value
    base = safe_health(raw)
    restarts, blocked = raw.get("restarts"), raw.get("blocked")
    readable = (
        type(restarts) is int
        and restarts >= 0
        and isinstance(blocked, list)
        and all(isinstance(name, str) and name in members for name in blocked)
    )
    missing = list(base.coverage.missing)
    if not readable:
        missing.append("broker_supervision_unreadable")
    return BrokerComponentHealth(
        state=base.state,
        reason=base.reason,
        restarts=restarts if readable else None,
        blocked=sorted(blocked) if readable else None,
        coverage=Coverage(complete=not missing, missing=missing),
    )


def _needs_restart(name: str, component: ComponentHealth) -> bool:
    return isinstance(component, BrokerComponentHealth) and (
        component.reason in {"restart_blocked", "recovery_required"} or bool(component.blocked)
    )


def _component_readers():
    """Every member of the worker group with a health of its own, in start order, then the camera: a new member
    shows here by itself (worker group spec §4)."""
    from backend.app.services import worker_group
    from backend.app.services.camera_runtime import camera_runtime_health

    group, members = worker_group.group, worker_group.MEMBERS
    for name in worker_group.START_ORDER:
        if members[name].health is None:
            continue
        arguments = _HEALTH_ARGUMENTS.get(name, {})

        def read(name=name, arguments=arguments):
            raw = group.member_health(name, **arguments)
            return safe_broker_health(raw, members) if name == "broker" else safe_health(raw)

        yield name, read
    yield "camera", lambda: safe_health(camera_runtime_health())


async def system_health(access, args, request_id):
    from backend.app.core.database import get_pool_status

    require(access, "bamdude_get_system_health")
    started = datetime.now(timezone.utc)
    components, evidence, findings = {}, [], []
    for name, read in _component_readers():
        try:
            component = read()
        except Exception:
            component = ComponentHealth(
                state="unknown",
                reason="source_unavailable",
                coverage=Coverage(complete=False, missing=["component_unavailable"]),
            )
        components[name] = component.model_dump(mode="json")
        eid = "worker:" + name
        evidence.append(
            Evidence(
                id=eid,
                source=name + "_cached_health",
                collected_at=datetime.now(timezone.utc),
                coverage=component.coverage,
            )
        )
        restart = _needs_restart(name, component)
        if component.state in {"unavailable", "stopped", "unknown"} or restart:
            explanation = f"{name} worker reports {component.state}."
            if restart and component.blocked:
                explanation += " Stopped until BamDude restarts: " + ", ".join(component.blocked) + "."
            findings.append(
                Finding(
                    code="worker_unavailable",
                    severity="warning",
                    certainty="insufficient_evidence" if component.state == "unknown" else "observed",
                    evidence_ids=[eid],
                    explanation=explanation,
                    next_steps=[
                        _RECOVER_BROKER
                        if restart and component.reason == "recovery_required"
                        else _RESTART_BAMDUDE
                        if restart
                        else NextStep(
                            action_kind="open_ui", explanation="Review local service status.", ui_link="/system"
                        )
                    ],
                )
            )
    missing_sources = []
    try:
        pool = get_pool_status()
    except Exception:
        pool = {}
        missing_sources.append("database_pool_unavailable")
    pool_data = {
        key: pool.get(key) if type(pool.get(key)) is int else None
        for key in ("current_size", "checked_out", "checked_in", "overflow")
    }
    pool_data["dialect"] = pool.get("dialect") if pool.get("dialect") in {"sqlite", "postgresql"} else "unknown"
    pool_data["config"] = {
        key: value if type(value) in {int, float} else None
        for key, value in pool.get("config", {}).items()
        if key in {"pool_size", "max_overflow", "pool_timeout", "pool_recycle"}
    }
    try:
        import psutil

        uptime = max(0.0, time.time() - psutil.Process().create_time())
    except Exception:
        uptime = None
    observer = {"availability": "unavailable_for_actor"}
    if access.permits(*RECOVERY_READ):
        from backend.app.services.print_state_observer import print_state_observer

        try:
            summary = print_state_observer.public_summary(None)
            # The observer's public summary is already a cached, scalar projection.
            observer = {"availability": "available", **summary}
        except Exception:
            observer = {"availability": "source_unavailable"}
            missing_sources.append("print_state_observer_unavailable")
    finished = datetime.now(timezone.utc)
    return ReadResult(
        request_id=request_id,
        collection_started_at=started,
        collection_finished_at=finished,
        data={
            "bamdude_version": APP_VERSION,
            "python_version": platform.python_version(),
            "process_uptime_seconds": uptime,
            "components": components,
            "database_pool": pool_data,
            "print_state_observer": observer,
        },
        evidence=evidence,
        findings=findings,
        coverage=Coverage(
            complete=not missing_sources and all(value["coverage"]["complete"] for value in components.values()),
            missing=sorted(
                set(missing_sources)
                | {reason for value in components.values() for reason in value["coverage"]["missing"]}
            ),
        ),
    )
