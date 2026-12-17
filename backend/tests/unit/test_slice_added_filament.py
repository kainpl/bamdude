"""A filament slot added in the Slice dialog, in a project without mixes (G01·Н §13, upstream #3826).

A slice has a slot if the file has it, the dialog added it and kept it, or the process settings print
with it. Every other slot past the file's own is trimmed – the profiles, colours, sides and per-slot
settings together, before the nozzle plan – and an added slot that survives is padded into the
project config the CLI reads. The padded plate map's entry is only there for its length: the nozzle
plan places an added slot as a filament of an automatic plate (person → size → spool → default).
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from backend.app.schemas.slicer import PresetRef, SliceRequest
from backend.app.schemas.slicer_pipeline import SlicerPipelineCreate, SlicerPipelineResponse, SlicerPipelineUpdate
from backend.app.services.slicer_3mf_pad import slot_count_for_slice
from backend.tests._fixtures.filament_padding_3826 import _DIR as FIXTURES, make_3mf
from backend.tests.integration.test_slice_nozzle_plan_route import CRASHED, RIGHT_SPOOL, Sidecar, run
from backend.tests.unit.services.test_slice_nozzle_plan_build import Manager
from backend.tests.unit.services.test_slice_nozzle_plan_map import RIGHT, f1, f2, pla_red, printer, spool

RED = "#FF0000"


@pytest.mark.parametrize(
    ("file_slots", "process_slots", "requested", "expected"),
    [
        (1, set(), 4, 1),
        (1, {2}, 4, 2),
        (1, {3}, 4, 3),
        (None, set(), 4, 4),
        # A project config with an empty filament_settings_id has no count to fit to.
        (0, set(), 3, 3),
        (2, {5}, 3, 3),
        (4, set(), 4, 4),
    ],
)
def test_slot_count_for_slice(file_slots, process_slots, requested, expected):
    assert slot_count_for_slice(file_slots, process_slots, requested) == expected


def test_slot_count_without_readable_process_slots():
    assert slot_count_for_slice(1, None, 3) == 1


# --- a request names at most every slot a Studio project holds; 16 is the dialog's Add limit -

_PRESETS = {
    "printer_preset": {"source": "standard", "id": "Bambu Lab H2D 0.4 nozzle"},
    "process_preset": {"source": "standard", "id": "0.20mm Standard @BBL H2D"},
}


def _refs(count: int) -> list[dict]:
    return [{"source": "standard", "id": "Bambu PLA Basic @BBL H2D"}] * count


def test_a_slice_takes_96_filaments_and_refuses_97():
    assert len(SliceRequest(**_PRESETS, filament_presets=_refs(96)).filament_presets) == 96
    with pytest.raises(ValidationError, match="filament_presets"):
        SliceRequest(**_PRESETS, filament_presets=_refs(97))


def test_a_file_with_more_than_16_filaments_of_its_own_is_not_refused_by_the_request():
    """16 is the dialog's limit for adding filaments, never a cap on a file's own (Studio holds 32; the
    sidecar takes a profile for each of them from version 6)."""
    assert len(SliceRequest(**_PRESETS, filament_presets=_refs(20)).filament_presets) == 20
    assert len(SlicerPipelineCreate(name="p", **_PRESETS, filament_presets=_refs(20)).filament_presets) == 20


def test_a_pipeline_create_and_update_refuse_97():
    with pytest.raises(ValidationError, match="filament_presets"):
        SlicerPipelineCreate(name="p", **_PRESETS, filament_presets=_refs(97))
    with pytest.raises(ValidationError, match="filament_presets"):
        SlicerPipelineUpdate(filament_presets=_refs(97))


def test_a_stored_pipeline_over_the_cap_still_reads_back():
    now = datetime.now(timezone.utc)
    response = SlicerPipelineResponse(
        id=1, created_by=None, created_at=now, updated_at=now, name="p", **_PRESETS, filament_presets=_refs(97)
    )
    assert len(response.filament_presets) == 97


# --- the nozzle plan: a padded plate entry is no pin (§13) ------------------------------------

h2d_red_right = printer(1, spool("PLA", RED.lstrip("#"), RIGHT))


def test_an_added_slot_beyond_the_file_is_placed_as_on_an_automatic_plate():
    from backend.app.services.slice_nozzle_plan import plan_filament_map, profile_extruders
    from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2D_VALUES

    h2d = profile_extruders(H2D_VALUES)
    used = {1: {1, 2, 3}}
    decision = plan_filament_map(h2d, [f1, f2, pla_red], None, {1: [1, 2, 1]}, 1, used, [h2d_red_right], file_slots=2)
    assert decision.sent == (1, 2, 2)
    assert decision.reasons == ("plate", "plate", "spool")
    # Without a spool to go by, the added slot takes the default side, which the retry sends too.
    decision = plan_filament_map(h2d, [f1, f2, pla_red], None, {1: [1, 2, 2]}, 1, used, [], file_slots=2)
    assert decision.sent == (1, 2, 1) and decision.reasons[2] is None
    assert decision.retry == (1, 2, 1)


def test_all_plates_agree_on_the_file_slots_only():
    from backend.app.services.slice_nozzle_plan import plan_filament_map, profile_extruders
    from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2D_VALUES

    h2d = profile_extruders(H2D_VALUES)
    used = {1: {1, 2, 3}, 2: {1, 2, 3}}
    manual = {1: [1, 2, 1], 2: [1, 2, 1]}
    decision = plan_filament_map(h2d, [f1, f2, pla_red], None, manual, 0, used, [h2d_red_right], file_slots=2)
    assert decision.sent == (1, 2, 2)
    assert not any("lost their own filament map" in line for line in decision.log)


# --- the slice ----------------------------------------------------------------------------------


def _project(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return json.loads(zf.read("Metadata/project_settings.config"))


def _plate_maps(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return zf.read("Metadata/model_settings.config").decode("utf-8")


def _manual_h2d() -> bytes:
    """The H2D fixture (PLA on the left, PETG on the right) with its plate's map set Manual."""
    settings = json.loads((FIXTURES / "h2d_dual.json").read_text(encoding="utf-8"))["model_settings"]
    settings = settings.replace(
        'key="filament_map_mode" value="Auto For Flush"', 'key="filament_map_mode" value="Manual"'
    )
    return make_3mf("h2d_dual", extra={"Metadata/model_settings.config": settings.encode("utf-8")})


def _request(count: int, **fields) -> SliceRequest:
    fields.setdefault("filament_colours", [RED] * count)
    return SliceRequest(
        printer_preset=PresetRef(source="local", id="1"),
        process_preset=PresetRef(source="local", id="2"),
        filament_presets=[PresetRef(source="local", id="3")] * count,
        export_3mf=True,
        plate=1,
        **fields,
    )


INTERFACE_ON_3 = {"support_interface_filament": "3", "enable_support": "1"}


async def test_unused_added_slot_is_trimmed_with_the_map(db_session):
    """M3: the added slot nothing prints with goes, its side and settings with it, so the plan's
    map is one entry per filament the slice keeps."""
    sidecar = Sidecar()
    request = _request(3, filament_map=[2, 1, 2], filament_overrides=[None, None, {"filament_flow_ratio": ["0.95"]}])
    await run(db_session, request, sidecar, source=make_3mf("h2d_dual"))
    [call] = sidecar.calls
    assert len(call["filament_profile_jsons"]) == 2
    assert call["filament_map"] == [2, 1]  # the person's pick for slot 1 stands
    assert len(_project(call["model_bytes"])["filament_settings_id"]) == 2


async def test_added_slot_on_manual_plate_follows_the_spool(db_session, printer_factory):
    """N6: the plate's map pins the file's two slots; the added interface slot goes where its spool sits."""
    h2d = await printer_factory(name="h2d", model="H2D")
    manager = Manager()
    manager.add(h2d.id, sources=[RIGHT_SPOOL])
    sidecar = Sidecar()
    await run(db_session, _request(3, process_overrides=INTERFACE_ON_3), sidecar, source=_manual_h2d(), manager=manager)
    [call] = sidecar.calls
    assert call["filament_map"] == [1, 2, 2]
    sent = call["model_bytes"]
    assert len(_project(sent)["filament_settings_id"]) == 3
    assert 'key="filament_maps" value="1 2 1"' in _plate_maps(sent)  # the length the CLI reads, no pin


async def test_added_interface_slot_is_padded_with_its_colour(db_session):
    sidecar = Sidecar()
    request = _request(3, process_overrides=INTERFACE_ON_3, filament_colours=[RED, RED, "#AABBCC"])
    await run(db_session, request, sidecar, source=make_3mf("h2d_dual"))
    [call] = sidecar.calls
    profiles = [json.loads(p) for p in call["filament_profile_jsons"]]
    assert len(profiles) == 3 and profiles[2]["filament_colour"] == ["#AABBCC"]
    project = _project(call["model_bytes"])
    assert len(project["filament_settings_id"]) == 3
    assert project["filament_colour"][2] == "#AABBCC"


async def test_added_slot_without_a_colour_is_white(db_session):
    sidecar = Sidecar()
    request = _request(3, process_overrides=INTERFACE_ON_3, filament_colours=[])
    await run(db_session, request, sidecar, source=make_3mf("h2d_dual"))
    [call] = sidecar.calls
    assert json.loads(call["filament_profile_jsons"][2])["filament_colour"] == ["#FFFFFF"]
    assert _project(call["model_bytes"])["filament_colour"][2] == "#FFFFFF"


async def test_the_file_settings_retry_slices_the_unpadded_file(db_session):
    """The retry with the file's own settings loads no filament profile for the added slot."""
    sidecar = Sidecar(failures=[CRASHED, CRASHED])
    _result, used_embedded = await run(
        db_session, _request(3, process_overrides=INTERFACE_ON_3), sidecar, source=make_3mf("h2d_dual")
    )
    assert used_embedded is True
    assert len(_project(sidecar.calls[0]["model_bytes"])["filament_settings_id"]) == 3
    assert len(_project(sidecar.embedded[0]["model_bytes"])["filament_settings_id"]) == 2


async def test_the_slice_as_designed_is_neither_trimmed_nor_padded(db_session):
    sidecar = Sidecar()
    await run(db_session, _request(3, use_embedded_settings=True), sidecar, source=make_3mf("h2d_dual"))
    assert sidecar.calls == []
    assert len(_project(sidecar.embedded[0]["model_bytes"])["filament_settings_id"]) == 2


async def test_an_equal_count_is_sent_as_is(db_session):
    source = make_3mf("h2d_dual")
    sidecar = Sidecar()
    await run(db_session, _request(2), sidecar, source=source)
    [call] = sidecar.calls
    assert len(call["filament_profile_jsons"]) == 2
    sent, original = _project(call["model_bytes"]), _project(source)
    for key in ("filament_settings_id", "filament_colour", "filament_type", "filament_map"):
        assert sent[key] == original[key]
