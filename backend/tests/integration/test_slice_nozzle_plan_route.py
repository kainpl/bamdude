"""The slice route sends what the nozzle plan decided, and its fallbacks keep a person's or a
nozzle's decision (G01·П1 §6 «Де відмова», §9).

The sidecar is a recording fake; the plan is the real one over an H2D profile and printers
held by a fake printer manager.
"""

from __future__ import annotations

import io
import json
import zipfile
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from backend.app.services.printer_feed_snapshot import FeedSource
from backend.app.services.slicer_api import ResolvedProfile, SidecarVersion, SlicerApiServerError, SliceResult
from backend.tests.unit.services.test_slice_hotend_rack_3987 import REPORT, RackManager
from backend.tests.unit.services.test_slice_nozzle_plan_build import Manager
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2D_VALUES, H3C_VALUES

H2D_PRINTER = {"name": "Bambu Lab H2D 0.4 nozzle", "printer_model": "Bambu Lab H2D", "from": "User"}
ARRANGE_FAILED = "Slicer CLI exit 235: An error occurred when auto-arranging object(s)."
CRASHED = "Slicer CLI crashed: exit -11"
RIGHT_SPOOL = FeedSource(id=0, kind="ams", material="PLA", color="FF0000", nozzles=(0,))


def source_3mf(*, model="Bambu Lab H2D", plates=None, filaments=1) -> bytes:
    """A project of ``plates`` ({plate: manual map or None}); every plate prints every filament."""
    plates = plates or {1: None}
    objects = "".join(
        f'<object id="{100 + p}"><metadata key="name" value="o{p}"/><metadata key="extruder" value="1"/>'
        + "".join(f'<part id="{p}{f}"><metadata key="extruder" value="{f}"/></part>' for f in range(1, filaments + 1))
        + "</object>"
        for p in plates
    )
    blocks = "".join(
        f'<plate><metadata key="plater_id" value="{p}"/>'
        + (
            f'<metadata key="filament_map_mode" value="Manual"/><metadata key="filament_maps" value="{m}"/>'
            if m
            else ""
        )
        + f'<model_instance><metadata key="object_id" value="{100 + p}"/></model_instance></plate>'
        for p, m in plates.items()
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/project_settings.config", json.dumps({"printer_model": model}))
        zf.writestr("Metadata/model_settings.config", f"<config>{objects}{blocks}</config>")
    return buf.getvalue()


def sliced() -> SliceResult:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/plate_1.gcode", "G0\n")
    return SliceResult(content=buf.getvalue(), print_time_seconds=60, filament_used_g=1.0, filament_used_mm=10.0)


class Sidecar:
    """Records every slice; ``failures`` are raised by the first slices, in order."""

    def __init__(self, failures=(), health=(True, SidecarVersion(1, 5))):
        self.failures = list(failures)
        self.health = health
        self.calls: list[dict] = []
        self.embedded: list[dict] = []

    async def resolve_profile(self, profile_json, category):
        if category == "machine":
            return ResolvedProfile(H2D_VALUES, "ok")
        if category == "filament":
            return ResolvedProfile(json.loads(profile_json), "ok")
        return ResolvedProfile(None, "sidecar_outdated")

    async def health_version(self, timeout=10.0):
        return self.health

    async def slice_with_profiles(self, **kwargs):
        self.calls.append(kwargs)
        if self.failures:
            raise SlicerApiServerError(self.failures.pop(0))
        return sliced()

    async def slice_without_profiles(self, **kwargs):
        self.embedded.append(kwargs)
        return sliced()

    async def close(self):
        return None

    def attempts(self):
        return [("map" if "filament_map" in c else "retry", c["arrange"]) for c in self.calls]


async def resolve(_db, _user, ref, slot, **_kwargs) -> str:
    if slot == "printer":
        return json.dumps(H2D_PRINTER)
    if slot == "filament":
        return json.dumps({"name": "Bambu PLA Basic @BBL H2D", "filament_type": ["PLA"], "filament_id": "GFA00"})
    return json.dumps({"name": "0.20mm Standard @BBL H2D", "from": "User"})


def slice_request(**fields):
    from backend.app.schemas.slicer import PresetRef, SliceRequest

    filaments = fields.pop("filaments", 1)
    return SliceRequest(
        printer_preset=PresetRef(source="local", id="1"),
        process_preset=PresetRef(source="local", id="2"),
        filament_presets=[PresetRef(source="local", id="3")] * filaments,
        filament_colours=["#FF0000"] * filaments,
        export_3mf=True,
        **fields,
    )


@contextmanager
def slicer_patched(sidecar, manager=None, slicer="bambu_studio"):
    """The slice runs against ``sidecar`` and the printers ``manager`` holds."""
    from backend.app.services import preset_resolver, printer_manager, slicer_3mf_convert, slicer_api, slicer_routing

    with (
        patch.object(preset_resolver, "resolve_preset_ref", new=AsyncMock(side_effect=resolve)),
        patch.object(
            slicer_routing,
            "resolve_slicer",
            new=AsyncMock(return_value=slicer_routing.SlicerTarget(slicer, base_url="http://x")),
        ),
        patch.object(slicer_api, "SlicerApiService", return_value=sidecar),
        patch.object(slicer_api, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch.object(printer_manager, "printer_manager", manager or Manager()),
        patch.object(slicer_3mf_convert, "merge_plate_3mfs", side_effect=lambda parts, **_: parts[0][1]),
    ):
        yield


async def run(db, request, sidecar, *, source=None, manager=None, target=None, slicer="bambu_studio"):
    from backend.app.api.routes.library import _run_slicer_with_fallback

    with slicer_patched(sidecar, manager, slicer):
        return await _run_slicer_with_fallback(
            db,
            model_bytes=source if source is not None else source_3mf(),
            model_filename="m.3mf",
            request=request,
            target_printer_id=target,
        )


@pytest.fixture
async def right_spool(printer_factory):
    printer = await printer_factory(name="h2d", model="H2D")
    manager = Manager()
    manager.add(printer.id, right=(0.4, "high_flow"), sources=[RIGHT_SPOOL])
    return printer, manager


async def test_plate_n_sends_map_and_flow(db_session, right_spool):
    _, manager = right_spool
    sidecar = Sidecar()
    await run(db_session, slice_request(plate=1), sidecar, manager=manager)
    [call] = sidecar.calls
    assert call["filament_map"] == [2]
    assert call["nozzle_volume_type"] == ["Standard", "High Flow"]


class RackSidecar(Sidecar):
    async def resolve_profile(self, profile_json, category):
        if category == "machine":
            return ResolvedProfile(H3C_VALUES, "ok")
        return await super().resolve_profile(profile_json, category)


async def test_a_direct_racks_hotends_go_in_place_of_the_flow(db_session, printer_factory):
    """An H3C sliced with no word about its rack is one Standard hotend (upstream #3987)."""
    printer = await printer_factory(name="h3c", model="H3C")
    manager = RackManager()
    manager.add(printer.id, REPORT)
    source = source_3mf(model="Bambu Lab H3C")
    sidecar = RackSidecar(health=(True, SidecarVersion(1, 8)))
    await run(db_session, slice_request(plate=1), sidecar, source=source, manager=manager)
    [call] = sidecar.calls
    assert call["hotend_rack"].volume_types == ("Standard",) * 7 + ("TPU285", "Standard")
    assert "nozzle_volume_type" not in call and "filament_map" not in call
    older = RackSidecar(health=(True, SidecarVersion(1, 7)))
    await run(db_session, slice_request(plate=1), older, source=source, manager=manager)
    assert "hotend_rack" not in older.calls[0]
    named = RackSidecar(health=(True, SidecarVersion(1, 8)))
    await run(db_session, slice_request(plate=1, nozzle_volume_type=["TPU285"]), named, source=source, manager=manager)
    assert "hotend_rack" not in named.calls[0] and named.calls[0]["nozzle_volume_type"] == ["TPU285"]


async def test_a_slice_that_fails_on_its_spools_hotends_is_left_to_the_slicer(db_session, printer_factory):
    """The spools placed the filaments, no person did: the rack goes again without the hotends."""
    printer = await printer_factory(name="h3c", model="H3C")
    manager = RackManager()
    manager.add(printer.id, REPORT)
    source = source_3mf(model="Bambu Lab H3C")
    sidecar = RackSidecar(health=(True, SidecarVersion(1, 8)), failures=["crash"])
    await run(db_session, slice_request(plate=1), sidecar, source=source, manager=manager)
    first, second = (call["hotend_rack"] for call in sidecar.calls)
    assert first.filaments == (1,) and second.filaments is None
    assert second.volume_types == first.volume_types and sidecar.embedded == []


async def test_plate_zero_one_map_for_all_plates(db_session):
    source = source_3mf(plates={1: "2 1", 2: "2 2"}, filaments=2)
    sidecar = Sidecar()
    await run(db_session, slice_request(plate=0, filaments=2), sidecar, source=source)
    [call] = sidecar.calls
    assert call["plate"] == 0 and call["filament_map"] == [2, 1]
    picked = Sidecar()
    await run(db_session, slice_request(plate=0, filaments=2, filament_map=[0, 2]), picked, source=source)
    assert [c["filament_map"] for c in picked.calls] == [[2, 2]]


async def test_cross_class_loop_map_per_plate_one_flow(db_session, printer_factory):
    printer = await printer_factory(name="h2d", model="H2D")
    manager = Manager()
    manager.add(printer.id, right=(0.4, "high_flow"))
    source = source_3mf(model="Bambu Lab X1 Carbon", plates={1: "2", 2: "1"})
    sidecar = Sidecar()
    await run(db_session, slice_request(plate=0), sidecar, source=source, manager=manager)
    assert [(c["plate"], c["filament_map"]) for c in sidecar.calls] == [(1, [2]), (2, [1])]
    assert {tuple(c["nozzle_volume_type"]) for c in sidecar.calls} == {("Standard", "High Flow")}


async def test_four_arrange_attempts_in_order(db_session, right_spool):
    _, manager = right_spool
    sidecar = Sidecar(failures=[ARRANGE_FAILED, ARRANGE_FAILED, CRASHED])
    source = source_3mf(model="Bambu Lab X1 Carbon")
    await run(db_session, slice_request(plate=1), sidecar, source=source, manager=manager)
    assert sidecar.attempts() == [("map", True), ("retry", True), ("map", False), ("retry", False)]


async def test_step3_map_failure_no_map_retry_no_embedded_retry(db_session, printer_factory):
    from fastapi import HTTPException

    printer = await printer_factory(name="h2d", model="H2D")
    manager = Manager()
    manager.add(printer.id, right=(0.2, "standard"))
    sidecar = Sidecar(failures=[CRASHED, CRASHED])
    with pytest.raises(HTTPException) as raised:
        await run(db_session, slice_request(plate=1), sidecar, manager=manager)
    assert raised.value.status_code == 502
    assert sidecar.attempts() == [("map", False)] and sidecar.calls[0]["filament_map"] == [1]
    assert sidecar.embedded == []


async def test_explicit_flow_blocks_embedded_retry(db_session):
    from fastapi import HTTPException

    sidecar = Sidecar(failures=[CRASHED])
    with pytest.raises(HTTPException) as raised:
        await run(db_session, slice_request(plate=1, nozzle_volume_type=["Standard", "High Flow"]), sidecar)
    assert raised.value.status_code == 502
    assert sidecar.calls[0]["nozzle_volume_type"] == ["Standard", "High Flow"] and sidecar.embedded == []


async def test_step4_only_map_allows_embedded_retry(db_session, right_spool):
    _, manager = right_spool
    sidecar = Sidecar(failures=[CRASHED, CRASHED])
    _result, used_embedded = await run(db_session, slice_request(plate=1), sidecar, manager=manager)
    assert sidecar.attempts() == [("map", False), ("retry", False)]
    assert used_embedded is True and len(sidecar.embedded) == 1
    assert "filament_map" not in sidecar.embedded[0] and "nozzle_volume_type" not in sidecar.embedded[0]


async def test_embedded_mode_plans_nothing(db_session, right_spool):
    from backend.app.services import slice_nozzle_plan

    _, manager = right_spool
    sidecar = Sidecar()
    with patch.object(slice_nozzle_plan, "build_plan", new=AsyncMock(side_effect=AssertionError("planned"))):
        await run(db_session, slice_request(plate=1, use_embedded_settings=True), sidecar, manager=manager)
    assert sidecar.calls == [] and len(sidecar.embedded) == 1
    assert "filament_map" not in sidecar.embedded[0]


def test_embedded_with_map_or_flow_is_422_at_the_door():
    with pytest.raises(ValidationError, match="file's own settings"):
        slice_request(use_embedded_settings=True, filament_map=[2])
    with pytest.raises(ValidationError, match="file's own settings"):
        slice_request(use_embedded_settings=True, nozzle_volume_type=["High Flow", None])
    assert slice_request(use_embedded_settings=True, filament_map=[0]).filament_map == [0]
    assert slice_request(use_embedded_settings=True, nozzle_volume_type=[None, None]).nozzle_volume_type is None


def test_map_length_mismatch_is_422_at_the_door():
    with pytest.raises(ValidationError, match="one entry per filament"):
        slice_request(filaments=2, filament_map=[1])
    with pytest.raises(ValidationError):
        slice_request(filament_map=[3])
    with pytest.raises(ValidationError):
        slice_request(nozzle_volume_type=["Hybrid", None])


async def test_doors_answer_422(async_client):
    body = {
        "printer_preset": {"source": "local", "id": "1"},
        "process_preset": {"source": "local", "id": "2"},
        "filament_presets": [{"source": "local", "id": "3"}],
    }
    for extra in ({"filament_map": [1, 2]}, {"use_embedded_settings": True, "nozzle_volume_type": ["High Flow"]}):
        response = await async_client.post("/api/v1/library/files/999999/slice", json={**body, **extra})
        assert response.status_code == 422, response.text


async def test_all_null_flow_list_is_not_sent_and_blocks_nothing(db_session, right_spool):
    _, manager = right_spool
    assert slice_request(nozzle_volume_type=[None, None]).nozzle_volume_type is None
    sidecar = Sidecar(failures=[CRASHED, CRASHED])
    _result, used_embedded = await run(
        db_session, slice_request(plate=1, nozzle_volume_type=[None, None]), sidecar, manager=manager
    )
    assert used_embedded is True


async def test_person_sides_on_sidecar_2_fail_outdated(db_session):
    from fastapi import HTTPException

    sidecar = Sidecar(health=(True, SidecarVersion(1, 2)))
    with pytest.raises(HTTPException) as raised:
        await run(db_session, slice_request(plate=1, filament_map=[2]), sidecar)
    assert raised.value.status_code == 409 and sidecar.calls == []


async def test_orca_slice_sends_the_plan_too(db_session, right_spool):
    _, manager = right_spool
    sidecar = Sidecar()
    await run(db_session, slice_request(plate=1), sidecar, manager=manager, slicer="orcaslicer")
    assert sidecar.calls[0]["filament_map"] == [2]


async def test_archive_reslice_targets_its_printer():
    from backend.app.api.routes import library

    seen = {}

    async def runner(db, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop")

    source_archive = SimpleNamespace(
        id=1,
        printer_id=7,
        file_path="a.3mf",
        extra_data={},
        filament_type=None,
        filament_color=None,
        sliced_for_model=None,
        print_name="a",
        layer_height=None,
        nozzle_diameter=None,
        makerworld_url=None,
        designer=None,
    )
    with patch.object(library, "_run_slicer_with_fallback", side_effect=runner), pytest.raises(RuntimeError):
        await library.slice_and_persist_as_archive(
            SimpleNamespace(),
            model_bytes=b"",
            model_filename="a.3mf",
            request=slice_request(),
            source_archive=source_archive,
            current_user_id=None,
        )
    assert seen["target_printer_id"] == 7
