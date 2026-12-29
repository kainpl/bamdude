"""A slot's filament settings reach the profile the slice sends, in the variant the slot prints
with, after the designer's values; they are marked for Studio in the sliced file (G01·Н §12).
"""

from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.schemas.slicer import PresetRef
from backend.app.services import slicer_api
from backend.app.services.slicer_api import ResolvedProfile, SliceResult
from backend.tests.integration.test_slice_mix_preview import base_dir, library_file  # noqa: F401
from backend.tests.integration.test_slice_nozzle_plan_route import RIGHT_SPOOL, Sidecar, run, slice_request
from backend.tests.unit.services.test_slice_nozzle_plan_build import Manager

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

H2D_PLA = {
    "name": "Bambu PLA Basic @BBL H2D",
    "filament_type": ["PLA"],
    "filament_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow", "Direct Drive E3D High Flow"],
    "filament_max_volumetric_speed": ["25", "40", "40"],
    "nozzle_temperature": ["220", "220", "220"],
}


class FilamentSidecar(Sidecar):
    """Flattens every filament to H2D PLA; the slice comes back as a project with two filaments."""

    async def resolve_profile(self, profile_json, category):
        if category == "filament":
            return ResolvedProfile({**H2D_PLA, **json.loads(profile_json)}, "ok")
        return await super().resolve_profile(profile_json, category)

    async def slice_with_profiles(self, **kwargs):
        await super().slice_with_profiles(**kwargs)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("3D/3dmodel.model", "<model/>")
            zf.writestr("Metadata/plate_1.gcode", "G0\n")
            zf.writestr(
                "Metadata/project_settings.config",
                json.dumps(
                    {
                        "filament_settings_id": ["a", "b"],
                        "different_settings_to_system": ["", "", "", ""],
                        "nozzle_temperature": ["220", "220"],
                        "filament_max_volumetric_speed": ["25", "40"],
                    }
                ),
            )
        return SliceResult(content=buf.getvalue(), print_time_seconds=60, filament_used_g=1.0, filament_used_mm=10.0)


def two_filament_source(*, changed: str = "") -> bytes:
    objects = (
        '<object id="101"><metadata key="name" value="o"/><metadata key="extruder" value="1"/>'
        '<part id="11"><metadata key="extruder" value="1"/></part>'
        '<part id="12"><metadata key="extruder" value="2"/></part></object>'
    )
    plate = (
        '<plate><metadata key="plater_id" value="1"/>'
        '<model_instance><metadata key="object_id" value="101"/></model_instance></plate>'
    )
    project = {
        "printer_model": "Bambu Lab H2D",
        "filament_settings_id": ["Bambu PLA Basic @BBL H2D", "Bambu PLA Basic @BBL H2D"],
        "different_settings_to_system": ["", "", changed, ""],
        "nozzle_temperature": ["220", "245"],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/project_settings.config", json.dumps(project))
        zf.writestr("Metadata/model_settings.config", f"<config>{objects}{plate}</config>")
    return buf.getvalue()


@pytest.fixture
async def right_on_high_flow(printer_factory):
    printer = await printer_factory(name="h2d", model="H2D")
    manager = Manager()
    manager.add(printer.id, right=(0.4, "high_flow"), sources=[RIGHT_SPOOL])
    return manager


def sent_filaments(sidecar) -> list[dict]:
    [call] = sidecar.calls
    return [json.loads(item) for item in call["filament_profile_jsons"]]


async def test_typed_value_goes_into_the_side_a_person_picked(db_session, right_on_high_flow):
    sidecar = FilamentSidecar()
    request = slice_request(
        filaments=2,
        filament_map=[2, 1],
        nozzle_volume_type=["Standard", "High Flow"],
        filament_overrides=[{"filament_max_volumetric_speed": 22}, {"nozzle_temperature": 230}],
    )
    await run(db_session, request, sidecar, source=two_filament_source(), manager=right_on_high_flow)
    first, second = sent_filaments(sidecar)
    # Slot 1 on the right side (High Flow), slot 2 on the left (Standard).
    assert first["filament_max_volumetric_speed"] == ["25", "22", "40"]
    assert second["nozzle_temperature"] == ["230", "220", "220"]


async def test_usual_slice_writes_every_variant(db_session, right_on_high_flow):
    sidecar = FilamentSidecar()
    request = slice_request(filaments=2, filament_overrides=[{"filament_max_volumetric_speed": 22}])
    await run(db_session, request, sidecar, source=two_filament_source(), manager=right_on_high_flow)
    first, second = sent_filaments(sidecar)
    # The spool placed the side and the retry goes without a map: either side, each with the flow
    # the plan cuts it with (left Standard, right High Flow) – never E3D, which neither side takes.
    assert first["filament_max_volumetric_speed"] == ["22", "22", "40"]
    assert "filament_max_volumetric_speed" not in second


async def test_designer_value_under_the_typed_one_and_recorded(db_session):
    sidecar = FilamentSidecar()
    request = slice_request(
        filaments=2,
        filament_map=[1, 1],
        nozzle_volume_type=["Standard", "Standard"],
        filament_design_overrides=[None, ["nozzle_temperature", "filament_max_volumetric_speed"]],
        filament_overrides=[None, {"filament_max_volumetric_speed": 18}],
    )
    # A bundled preset: Studio reapplies the project's changes of a stock profile on reopen.
    stock = PresetRef(source="standard", id="Bambu PLA Basic @BBL H2D")
    request = request.model_copy(update={"filament_presets": [stock, stock]})
    result, _ = await run(db_session, request, sidecar, source=two_filament_source(changed="nozzle_temperature"))
    _, second = sent_filaments(sidecar)
    # The file's 245 for slot 2 (its own value, from the original), the typed 18 over the profile.
    assert second["nozzle_temperature"] == ["245", "220", "220"]
    assert second["filament_max_volumetric_speed"] == ["18", "40", "40"]
    with zipfile.ZipFile(io.BytesIO(result.content)) as zf:
        changed = json.loads(zf.read("Metadata/project_settings.config"))["different_settings_to_system"]
    assert changed[2].split(";") == ["filament_max_volumetric_speed", "nozzle_temperature"]


async def test_as_designed_slice_takes_no_filament_settings(db_session):
    sidecar = FilamentSidecar()
    request = slice_request(filaments=2, use_embedded_settings=True, filament_overrides=[{"nozzle_temperature": 230}])
    await run(db_session, request, sidecar, source=two_filament_source())
    assert sidecar.calls == [] and len(sidecar.embedded) == 1


async def test_preset_values_filament_slot(async_client):
    from backend.app.api.routes import slicer_presets
    from backend.app.services import preset_resolver, slicer_routing

    service = AsyncMock()
    service.resolve_profile = AsyncMock(return_value=ResolvedProfile(H2D_PLA, "ok"))
    with (
        patch.object(slicer_presets, "resolve_preset_ref", new=AsyncMock(return_value='{"inherits": "x"}')) as ref,
        patch.object(
            slicer_routing,
            "resolve_slicer",
            new=AsyncMock(return_value=slicer_routing.SlicerTarget("bambu_studio", base_url="http://x")),
        ),
        patch.object(slicer_api, "SlicerApiService", return_value=service),
    ):
        response = await async_client.get(
            "/api/v1/slicer/preset-values", params={"source": "standard", "id": "x", "slot": "filament"}
        )
    assert response.status_code == 200, response.text
    assert response.json() == {"resolved": True, "values": H2D_PLA, "reason": "ok"}
    assert ref.await_args.args[3] == "filament"
    service.resolve_profile.assert_awaited_once_with('{"inherits": "x"}', "filament")
    assert preset_resolver is not None


async def test_plates_offer_the_designers_filament_settings(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, two_filament_source(changed="nozzle_temperature;post_process"))
    response = await async_client.get(f"/api/v1/library/files/{lib.id}/plates")
    assert response.status_code == 200, response.text
    offered = response.json()["design_filament_overrides"]
    # By the file's slot; a key naming a program is never offered.
    assert offered == {"2": [{"key": "nozzle_temperature", "value": "245", "by_variant": {}, "printer_coupled": True}]}
