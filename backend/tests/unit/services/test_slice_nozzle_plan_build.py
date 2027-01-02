"""The nozzle plan reads the profile, the sidecar's version and the printers once per slice
(G01·П1 §4, §5, §6 «Старіший сайдкар»)."""

from __future__ import annotations

import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.core import printer_scope
from backend.app.services import domain_authority
from backend.app.services.bambu_mqtt import NozzleInfo
from backend.app.services.printer_feed_snapshot import FeedSource
from backend.app.services.slice_nozzle_plan import build_plan
from backend.app.services.slicer_api import ResolvedProfile, SidecarVersion, SlicerApiUnavailableError
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2D_VALUES

RED = "#FF0000"


def filament(material="PLA", colour=RED, name="Bambu PLA Basic @BBL H2D", family="GFA00"):
    return json.dumps({"name": name, "filament_type": [material], "filament_id": family, "filament_colour": [colour]})


class Service:
    def __init__(self, machine=H2D_VALUES, *, reason="ok", raises=False, health=(True, SidecarVersion(1, 5))):
        self.machine, self.reason, self.raises, self.health = machine, reason, raises, health
        self.calls: list[str] = []
        self.health_calls = 0

    async def resolve_profile(self, profile_json, category):
        self.calls.append(category)
        if category == "machine":
            if self.raises:
                raise SlicerApiUnavailableError("down")
            return ResolvedProfile(self.machine if self.reason == "ok" else None, self.reason)
        return ResolvedProfile(json.loads(profile_json), "ok")

    async def health_version(self, timeout=10.0):
        self.health_calls += 1
        return self.health


class Manager:
    def __init__(self):
        self.clients: dict[int, tuple] = {}

    def add(self, printer_id, *, left=(0.4, "standard"), right=(0.4, "standard"), sources=(), connected=True):
        state = SimpleNamespace(
            connected=connected,
            nozzles=[NozzleInfo(nozzle_flow=right[1] or ""), NozzleInfo(nozzle_flow=left[1] or "")],
            nozzle_rack=[],
        )
        snapshot = SimpleNamespace(
            model="H2D",
            nozzle_diameters={0: (right[0],), 1: (left[0],)},
            rack=SimpleNamespace(hotends=()),
            layout=SimpleNamespace(direct_rack=False),
            sources=tuple(sources),
        )
        self.clients[printer_id] = (state, snapshot)

    def peek_status(self, printer_id):
        entry = self.clients.get(printer_id)
        return (entry[0], 0.0, False) if entry else (None, None, False)

    def get_feed_snapshot(self, printer_id):
        return self.clients[printer_id][1]

    def get_status(self, printer_id):
        raise AssertionError("the plan never asks get_status")

    def is_connected(self, printer_id):
        raise AssertionError("the plan never asks is_connected")


def source_3mf(*, project=None, plates=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        if project is not None:
            zf.writestr("Metadata/project_settings.config", json.dumps(project))
        if plates is not None:
            blocks = "".join(
                f'<plate><metadata key="plater_id" value="{pid}"/>'
                + (
                    f'<metadata key="filament_map_mode" value="Manual"/><metadata key="filament_maps" value="{m}"/>'
                    if m
                    else ""
                )
                + "</plate>"
                for pid, m in plates.items()
            )
            zf.writestr("Metadata/model_settings.config", f"<config>{blocks}</config>")
    return buf.getvalue()


def request(*, plate=1, flow=None, fmap=None):
    return SimpleNamespace(plate=plate, nozzle_volume_type=flow, filament_map=fmap)


async def plan(
    db, service, manager, *, req=None, filaments=None, source=None, plates=None, authority=None, target=None
):
    req = req or request()
    filaments = filaments or [filament()]
    return await build_plan(
        db,
        service=service,
        slicer="bambu_studio",
        printer_json="{}",
        filament_jsons=filaments,
        filament_colours=[],
        request=req,
        source_3mf=source,
        plates=plates or [req.plate or 1],
        authority=authority,
        printer_manager=manager,
        target_printer_id=target,
    )


@pytest.fixture
async def h2d(printer_factory):
    return await printer_factory(name="h2d-a", model="H2D")


async def test_profile_resolved_once_per_slice(db_session, h2d):
    manager = Manager()
    manager.add(h2d.id, sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(1,))])
    service = Service()
    await plan(
        db_session, service, manager, req=request(plate=0), plates=[0], source=source_3mf(plates={1: None, 2: None})
    )
    assert service.calls.count("machine") == 1 and service.calls.count("filament") == 1
    service = Service()
    await plan(db_session, service, manager, req=request(plate=0), plates=[1, 2, 3])
    assert service.calls.count("machine") == 1


@pytest.mark.parametrize("reason", ["preset_unresolved", "sidecar_outdated", "sidecar_unavailable", "raise"])
async def test_each_unresolved_reason_plans_nothing_from_printers(db_session, h2d, reason):
    manager = Manager()
    manager.add(h2d.id, sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(1,))])
    service = Service(reason=reason, raises=reason == "raise")
    result = await plan(db_session, service, manager, source=source_3mf(plates={1: "2"}))
    assert result.flow is None and result.maps[1].sent is None
    assert any("not resolved" in line for line in result.log)
    assert any("own filament map is not sent" in line for line in result.log)
    explicit = await plan(
        db_session, Service(reason=reason, raises=reason == "raise"), manager, req=request(flow=["High Flow", None])
    )
    assert explicit.flow == ("High Flow", "Standard")


async def test_target_printer_taken_only_when_every_condition_holds(db_session, printer_factory, monkeypatch):
    first = await printer_factory(name="first", model="H2D")
    target = await printer_factory(name="target", model="H2D")
    archived = await printer_factory(name="archived", model="H2D", archived=True)
    inactive = await printer_factory(name="inactive", model="H2D", is_active=False)
    other_model = await printer_factory(name="x1c", model="X1C")
    unheard = await printer_factory(name="unheard", model="H2D")
    manager = Manager()
    manager.add(first.id, right=(0.4, "standard"))
    manager.add(target.id, right=(0.4, "high_flow"))
    for p in (archived, inactive, other_model):
        manager.add(p.id, right=(0.4, "high_flow"))
    result = await plan(db_session, Service(), manager, target=target.id)
    assert result.flow_sources[1] == ("printer", target.id)
    for refused in (archived.id, inactive.id, other_model.id, unheard.id, 99999):
        result = await plan(db_session, Service(), manager, target=refused)
        assert result.flow_sources[1] == ("printer", first.id)
        assert any("target printer" in line for line in result.log)

    async def outside(db, authority):
        return frozenset({first.id})

    monkeypatch.setattr(printer_scope, "writer_scope", outside)
    result = await plan(db_session, Service(), manager, target=target.id)
    assert result.flow_sources[1] == ("printer", first.id)


async def test_revoked_key_reads_no_printer(db_session, h2d, monkeypatch):
    async def revoked(db, authority, **kwargs):
        raise HTTPException(403, "Authority changed")

    monkeypatch.setattr(domain_authority, "fresh", revoked)
    manager = Manager()
    manager.add(h2d.id, sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(1,))])
    result = await plan(db_session, Service(), manager, authority=object())
    assert result.flow is None and result.maps[1].sent is None


async def test_auth_db_failure_is_a_job_error(db_session, h2d, monkeypatch):
    async def down(db, authority, **kwargs):
        raise HTTPException(503, "Authentication database unavailable")

    monkeypatch.setattr(domain_authority, "fresh", down)
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, Service(), Manager(), authority=object())
    assert raised.value.status_code == 503


def _closed_right(manager, printer_id):
    manager.add(printer_id, right=(0.2, "standard"))


async def test_sidecar_2_step3_map_is_outdated(db_session, h2d):
    manager = Manager()
    _closed_right(manager, h2d.id)
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, Service(health=(True, SidecarVersion(1, 2))), manager)
    assert raised.value.status_code == 409


async def test_sidecar_2_step4_map_dropped_with_log(db_session, h2d):
    manager = Manager()
    manager.add(h2d.id, sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(1,))])
    result = await plan(db_session, Service(health=(True, SidecarVersion(1, 2))), manager)
    assert result.maps[1].sent is None and result.flow is None
    assert result.maps[1].reasons == (None,)
    assert any("too old" in line for line in result.log)
    manual = await plan(
        db_session, Service(health=(True, SidecarVersion(1, 2))), Manager(), source=source_3mf(plates={1: "2"})
    )
    assert manual.maps[1].sent is None


async def test_sidecar_4_planned_tpu_becomes_standard_explicit_is_outdated(db_session, h2d):
    manager = Manager()
    manager.add(h2d.id, right=(0.4, "tpu_high_flow"))
    result = await plan(db_session, Service(health=(True, SidecarVersion(1, 4))), manager)
    assert result.flow == ("Standard", "Standard")
    # The container is too old, not the profile: the preview says so.
    assert result.flow_sources[1] == ("outdated", None)
    assert any("TPU High Flow" in line for line in result.log)
    with pytest.raises(HTTPException) as raised:
        await plan(
            db_session, Service(health=(True, SidecarVersion(1, 4))), manager, req=request(flow=[None, "TPU High Flow"])
        )
    assert raised.value.status_code == 409
    keeps = await plan(
        db_session, Service(health=(True, SidecarVersion(1, 4))), manager, req=request(flow=[None, "High Flow"])
    )
    assert keeps.flow == ("Standard", "High Flow")


async def test_sidecar_5_under_higher_required_keeps_names(db_session, h2d, monkeypatch):
    from backend.app.services import slicer_api

    monkeypatch.setattr(slicer_api, "REQUIRED_SIDECAR_VERSION", SidecarVersion(1, 9))
    manager = Manager()
    manager.add(h2d.id, right=(0.4, "tpu_high_flow"))
    assert (await plan(db_session, Service(health=(True, SidecarVersion(1, 5))), manager)).flow == (
        "Standard",
        "TPU High Flow",
    )


async def test_health_without_version_is_below_three(db_session, h2d):
    manager = Manager()
    manager.add(h2d.id, right=(0.4, "high_flow"))
    result = await plan(db_session, Service(health=(True, None)), manager)
    assert result.flow is None
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, Service(health=(True, None)), manager, req=request(flow=["Standard", "High Flow"]))
    assert raised.value.status_code == 409


async def test_health_timeout_is_no_answer(db_session, h2d):
    no_answer = (False, None)
    manager = Manager()
    _closed_right(manager, h2d.id)
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, Service(health=no_answer), manager)
    assert raised.value.status_code == 503
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, Service(health=no_answer), Manager(), source=source_3mf(plates={1: "2"}))
    assert raised.value.status_code == 503
    manager = Manager()
    manager.add(
        h2d.id,
        right=(0.4, "high_flow"),
        sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(1,))],
    )
    result = await plan(db_session, Service(health=no_answer), manager)
    assert result.flow is None and result.maps[1].sent is None
    assert any("did not answer" in line for line in result.log)


async def test_nothing_to_send_asks_no_health(db_session, h2d):
    manager = Manager()
    manager.add(h2d.id, left=(0.4, None))
    service = Service()
    result = await plan(db_session, service, manager)
    assert result.flow is None and service.health_calls == 0


async def test_printer_whose_client_left_is_skipped(db_session, printer_factory):
    gone = await printer_factory(name="gone", model="H2D")
    kept = await printer_factory(name="kept", model="H2D")
    manager = Manager()
    manager.add(gone.id, right=(0.4, "high_flow"))
    manager.add(kept.id, right=(0.4, "standard"))

    class Leaving(Manager):
        def peek_status(self, printer_id):
            if printer_id == gone.id and self.asked.get(printer_id):
                return None, None, False
            self.asked[printer_id] = True
            return super().peek_status(printer_id)

    leaving = Leaving()
    leaving.clients, leaving.asked = manager.clients, {}
    result = await plan(db_session, Service(), leaving)
    assert result.flow_sources[1] == ("printer", kept.id)


async def test_r4_flow_planned_for_extruder_one(db_session, printer_factory):
    a = await printer_factory(name="a", model="H2D")
    b = await printer_factory(name="b", model="H2D")
    manager = Manager()
    manager.add(a.id, left=(0.4, "standard"), right=(0.2, "high_flow"))
    manager.add(b.id, left=(0.4, "standard"), right=(0.2, "high_flow"))
    result = await plan(db_session, Service(), manager)
    assert result.maps[1].sent == (1,)
    assert result.flow == ("Standard", "High Flow")


async def test_the_projects_flow_fills_a_null(db_session, h2d):
    source = source_3mf(project={"nozzle_volume_type": ["High Flow", "High Flow"]})
    result = await plan(db_session, Service(), Manager(), req=request(flow=["Standard", None]), source=source)
    assert result.flow == ("Standard", "High Flow") and result.flow_sources[1] == ("project", None)


async def test_retry_and_embedded_retry_follow_the_plan(db_session, h2d):
    manager = Manager()
    manager.add(h2d.id, sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(1,))])
    result = await plan(db_session, Service(), manager)
    assert result.map_for(1) == [1] and result.retry_allowed(1) and result.retry_map(1) is None
    assert result.embedded_retry_allowed
    explicit = await plan(db_session, Service(), manager, req=request(flow=["Standard", None]))
    assert not explicit.embedded_retry_allowed
    picked = await plan(db_session, Service(), manager, req=request(fmap=[2]))
    assert not picked.embedded_retry_allowed and not picked.retry_allowed(1)


async def test_an_h2cs_one_filament_is_read_and_placed(db_session, printer_factory):
    from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2C_VALUES

    printer = await printer_factory(name="h2c", model="H2C")
    manager = Manager()
    manager.add(printer.id, sources=[FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(0,))])
    result = await plan(db_session, Service(H2C_VALUES), manager)
    assert result.maps[1].sent == (2,) and result.maps[1].reasons == ("spool",)
