"""Objects turned and moved in the Slice dialog, for one slice (upstream #3971).

The edits go into the copy the slicer gets, whichever path slices it; what the slicer lays out by itself
takes their place; and a place off the bed or on top of another object refuses the slice before the slicer.
"""

from __future__ import annotations

import io
import json
import re
import struct
import zipfile
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.app.api.routes import library as library_routes
from backend.app.services.slicer_api import ResolvedProfile
from backend.tests._fixtures.project_3mf import make_project_3mf
from backend.tests.integration.test_slice_nozzle_plan_route import (
    ARRANGE_FAILED,
    Sidecar,
    slice_request,
    slicer_patched,
)

pytestmark = pytest.mark.integration

A1 = "Bambu Lab A1"
H2D = "Bambu Lab H2D"
X2D = "Bambu Lab X2D"


def square(side: int) -> list[str]:
    return ["0x0", f"{side}x0", f"{side}x{side}", f"0x{side}"]


def project(items=((50, 50), (100, 50)), plates=None, *, model=H2D, bed=350) -> bytes:
    """10 mm cubes at ``items``, one object placed several times, on plate 1 unless ``plates`` says."""
    plates = plates or [[(2, i) for i in range(len(items))]]
    made = make_project_3mf([{"id": 2, "name": "Cube.stl", "items": list(items)}], plates)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(made)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "Metadata/project_settings.config":
                settings = {"printer_model": model, "filament_colour": ["#FF0000"]}
                data = json.dumps(settings | ({"printable_area": square(bed)} if bed else {}))
            dst.writestr(info, data)
    return out.getvalue()


def placed(model_bytes: bytes) -> list[list[float]]:
    """The build items' transforms in the file."""
    with zipfile.ZipFile(io.BytesIO(model_bytes)) as zf:
        found = re.findall(r'<item [^>]*transform="([^"]+)"', zf.read("3D/3dmodel.model").decode())
    return [[round(float(v), 3) for v in text.split()] for text in found]


def settings_of(model_bytes: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(model_bytes)) as zf:
        return json.loads(zf.read("Metadata/project_settings.config"))


def with_settings(source: bytes, **settings) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "Metadata/project_settings.config":
                data = json.dumps(json.loads(data) | settings)
            dst.writestr(info, data)
    return out.getvalue()


class Slicer(Sidecar):
    """``bed``: the side of the printer preset's bed, or None when the preset does not resolve.

    ``made_for``: the printers the process preset says it is made for; None when it does not resolve.
    """

    def __init__(self, *args, bed: int | None = 350, made_for: list[str] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.bed = bed
        self.made_for = made_for
        self.closed = 0

    async def resolve_profile(self, profile_json, category):
        if category == "process" and self.made_for is not None:
            return ResolvedProfile({"compatible_printers": self.made_for}, "ok")
        if category != "machine":
            return await super().resolve_profile(profile_json, category)
        known = (await super().resolve_profile(profile_json, category)).values or {}
        values = {key: value for key, value in known.items() if key != "printable_area"}
        return ResolvedProfile(values | ({"printable_area": square(self.bed)} if self.bed else {}), "ok")

    async def close(self):
        self.closed += 1


async def cut(db, sidecar, source=None, *, name="m.3mf", slicer="bambu_studio", **fields):
    with slicer_patched(sidecar, slicer=slicer):
        return await library_routes._run_slicer_with_fallback(
            db, model_bytes=source or project(), model_filename=name, request=slice_request(**fields)
        )


async def refusal(db, sidecar, source=None, **fields) -> str:
    with pytest.raises(HTTPException) as refused:
        await cut(db, sidecar, source, **fields)
    assert refused.value.status_code == 400
    assert sidecar.closed == 1
    return refused.value.detail


async def test_the_slicer_gets_the_object_turned_and_moved(db_session):
    sidecar = Slicer()
    source = project()

    await cut(
        db_session,
        sidecar,
        source,
        plate=1,
        object_rotations=[{"instance_index": 1, "z": 90, "translate_x_mm": 7, "translate_y_mm": -3}],
    )

    [call] = sidecar.calls
    # Turned about its own centre (105, 55): the corner that was at 100, 50 is at 110, 50, then the move.
    assert placed(call["model_bytes"]) == [
        [1, 0, 0, 0, 1, 0, 0, 0, 1, 50, 50, 0],
        [0, 1, 0, -1, 0, 0, 0, 0, 1, 117, 47, 0],
    ]
    assert call["arrange"] is False
    assert placed(source)[1][9:] == [100, 50, 0]


@pytest.mark.parametrize("embedded", [False, True], ids=["profiles", "as designed"])
async def test_both_ways_of_slicing_get_the_edit(db_session, embedded):
    sidecar = Slicer()

    await cut(
        db_session,
        sidecar,
        plate=1,
        use_embedded_settings=embedded,
        object_rotations=[{"instance_index": 0, "translate_x_mm": 5}],
    )

    [call] = sidecar.embedded if embedded else sidecar.calls
    assert placed(call["model_bytes"])[0][9:] == [55, 50, 0]


@pytest.mark.parametrize(
    "fields, kept",
    [
        ({"auto_arrange": True}, [0, 1, 0, -1, 0, 0, 0, 0, 1, 60, 50, 0]),
        # What room an object needs is not known before the slicer has turned it.
        ({"auto_orient": True}, [1, 0, 0, 0, 1, 0, 0, 0, 1, 50, 50, 0]),
        ({"auto_arrange": True, "auto_orient": True}, [1, 0, 0, 0, 1, 0, 0, 0, 1, 50, 50, 0]),
    ],
)
async def test_what_the_slicer_does_itself_takes_the_edits_place(db_session, fields, kept):
    sidecar = Slicer()

    await cut(
        db_session,
        sidecar,
        plate=1,
        object_rotations=[{"instance_index": 0, "z": 90, "translate_x_mm": 5}],
        **fields,
    )

    assert placed(sidecar.calls[0]["model_bytes"])[0] == kept


async def test_copies_of_a_turned_object_are_turned_too(db_session):
    """And its move is dropped: the slicer lays the copies out."""
    sidecar = Slicer()

    await cut(
        db_session,
        sidecar,
        project([(50, 50)]),
        plate=1,
        copies=3,
        object_rotations=[{"instance_index": 0, "z": 90, "translate_x_mm": 900}],
    )

    [call] = sidecar.calls
    assert call["arrange"] is True
    assert placed(call["model_bytes"]) == [[0, 1, 0, -1, 0, 0, 0, 0, 1, 60, 50, 0]] * 3


async def test_an_object_moved_off_the_bed_is_refused_before_the_slicer(db_session):
    sidecar = Slicer(bed=256)

    said = await refusal(
        db_session,
        sidecar,
        project(bed=256),
        plate=1,
        object_rotations=[{"instance_index": 1, "translate_x_mm": 200}],
    )

    assert "object #2 is outside the bed of the selected printer" in said
    assert sidecar.calls == []


async def test_an_object_moved_onto_another_is_refused(db_session):
    sidecar = Slicer()

    said = await refusal(db_session, sidecar, plate=1, object_rotations=[{"instance_index": 1, "translate_x_mm": -45}])

    assert "objects #1 and #2 may overlap" in said
    assert sidecar.calls == []


async def test_an_unknown_bed_is_a_refusal_and_never_a_guess(db_session):
    sidecar = Slicer(bed=None)

    said = await refusal(db_session, sidecar, plate=1, object_rotations=[{"instance_index": 0, "z": 45}])

    assert "bed size of the selected printer is not known" in said
    assert sidecar.calls == []


async def test_a_smaller_printer_of_the_same_class_is_checked_as_the_slicer_recentres_it(db_session):
    """An object at 300 mm of the H2D's bed fits the X2D: Bambu Studio puts the plate in the middle."""
    sidecar = Slicer(bed=256)

    with patch.object(library_routes, "_preset_printer_model", return_value="X2D"):
        await cut(db_session, sidecar, project([(300, 50)]), plate=1, object_rotations=[{"instance_index": 0, "z": 90}])

    assert len(sidecar.calls) == 1


async def test_another_printer_needs_the_files_own_bed(db_session):
    sidecar = Slicer(bed=256)

    with patch.object(library_routes, "_preset_printer_model", return_value="X2D"):
        said = await refusal(
            db_session, sidecar, project(bed=None), plate=1, object_rotations=[{"instance_index": 0, "z": 90}]
        )

    assert "does not say what bed" in said


# --- A project made for another printer's bed: Bambu Studio leaves the plate where it was ----------


def on_x2d():
    """The H2D project of these tests is sliced for a printer of the same class with another bed."""
    return patch.object(library_routes, "_preset_printer_model", return_value="X2D")


@pytest.mark.parametrize(
    "bed, x, y",
    [
        (256, [148, 98], 123),  # smaller: the objects (250…310, 50…60) come to the middle
        (400, [325, 275], 75),  # larger: with the middle of the old bed
        (350, [300, 250], 50),
    ],
)
async def test_bambu_studio_gets_the_plate_on_the_new_bed(db_session, bed, x, y):
    sidecar = Slicer(bed=bed)
    source = project([(300, 50), (250, 50)])

    with on_x2d():
        await cut(db_session, sidecar, source, plate=1)

    assert [item[9:] for item in placed(sidecar.calls[0]["model_bytes"])] == [[x[0], y, 0], [x[1], y, 0]]


async def test_every_plate_keeps_its_place_in_the_project(db_session):
    """The slicer counts the plates by the bed the file names, the new one: plate 2 begins at 307.2 mm."""
    sidecar = Slicer(bed=256)

    with on_x2d():
        await cut(db_session, sidecar, project([(300, 50), (430, 50)], [[(2, 0)], [(2, 1)]]), plate=0)

    assert [item[9:] for item in placed(sidecar.calls[0]["model_bytes"])] == [[123, 123, 0], [430.2, 123, 0]]


async def test_orcaslicer_moves_the_plates_itself_and_gets_them_as_they_are(db_session):
    sidecar = Slicer(bed=256)
    source = project([(300, 50)])

    with on_x2d():
        await cut(db_session, sidecar, source, plate=1, slicer="orcaslicer")

    assert placed(sidecar.calls[0]["model_bytes"]) == placed(source)


async def test_a_process_for_other_printers_changes_nothing_of_that(db_session):
    """Bambu Studio would move the plates itself then; the copy already names the new bed, so it has nothing to do."""
    sidecar = Slicer(bed=256, made_for=["Bambu Lab A1 mini 0.4 nozzle"])

    with on_x2d():
        await cut(db_session, sidecar, project([(300, 50)]), plate=1)

    assert placed(sidecar.calls[0]["model_bytes"])[0][9:] == [123, 123, 0]
    assert settings_of(sidecar.calls[0]["model_bytes"])["printable_area"] == square(256)


async def test_a_sliced_file_is_sliced_again_for_another_bed(db_session):
    """The usual «slice again» of an archive: its file carries the old G-code."""
    buf = io.BytesIO(project([(300, 50)]))
    with zipfile.ZipFile(buf, "a") as zf:
        zf.writestr("Metadata/plate_1.gcode", "G0\n")
    sidecar = Slicer(bed=256)

    with on_x2d():
        await cut(db_session, sidecar, buf.getvalue(), name="m.gcode.3mf", plate=1)

    assert placed(sidecar.calls[0]["model_bytes"])[0][9:] == [123, 123, 0]


@pytest.mark.parametrize("slicer, x", [("bambu_studio", 97), ("orcaslicer", 97)])
async def test_a_renumbered_copy_is_moved_from_the_files_own_bed(slicer, x):
    """The slicer's renumbering names the new bed and leaves the objects: no slicer moves the plate after it."""
    from backend.app.services.object_placement import laid_out

    model, _name = await laid_out(
        project([(50, 50)], bed=350),
        source_bytes=project([(50, 50)], bed=256),
        service=Slicer(bed=350),
        slicer=slicer,
        model_filename="m.3mf",
        edits=[],
        plate=1,
        printer_json=json.dumps({"name": H2D, "printable_area": square(350), "printable_height": "325"}),
        process_json="{}",
        process_values=None,
        filament_jsons=["{}"],
        slots={1: {1}},
        other_printer=True,
    )

    assert placed(model)[0][9:] == [x, x, 0]


@pytest.mark.parametrize("slicer", ["bambu_studio", "orcaslicer"])
@pytest.mark.parametrize("moved", [True, False])
async def test_a_moved_object_stays_on_a_plate_printed_object_by_object(slicer, moved):
    """Beds of one size, heads of two: the slicer lays such a plate out anew when the file names the old head.

    Without a move that is the slicer's business; with one the place is the person's.
    """
    from backend.app.schemas.slicer import ObjectRotation
    from backend.app.services.object_placement import apply_edits, laid_out

    source = with_settings(project([(50, 50)], bed=256), extruder_clearance_height_to_rod="34")
    edits = [ObjectRotation(instance_index=0, translate_x_mm=5 if moved else 0, z=90)]
    printer = {"name": A1, "printable_area": square(256), "extruder_clearance_height_to_rod": "25"}
    model, _name = await laid_out(
        await apply_edits(source, "m.3mf", edits),
        source_bytes=source,
        service=Slicer(bed=256),
        slicer=slicer,
        model_filename="m.3mf",
        edits=edits,
        plate=1,
        printer_json=json.dumps(printer),
        process_json="{}",
        process_values=None,
        filament_jsons=["{}"],
        slots={1: {1}},
        other_printer=True,
    )

    assert settings_of(model).get("extruder_clearance_height_to_rod") == (None if moved else "34")
    assert settings_of(model)["printer_model"] == H2D


@pytest.mark.parametrize("as_designed", [True, False])
@pytest.mark.parametrize("says_the_head", [True, False])
async def test_a_move_on_the_files_own_printer_is_kept_object_by_object(as_designed, says_the_head):
    """OrcaSlicer compares the file's 47.4 as a float with the slice's double: the same head is another one.

    A slice as designed has no other word on the head, so the number stays, as a float holds it.
    """
    from backend.app.schemas.slicer import ObjectRotation
    from backend.app.services.object_placement import apply_edits, laid_out

    source = project([(50, 50)], bed=256)
    if says_the_head:
        source = with_settings(source, extruder_clearance_height_to_rod="47.4", extruder_clearance_max_radius="96")
    edits = [ObjectRotation(instance_index=0, translate_x_mm=5)]
    model, _name = await laid_out(
        await apply_edits(source, "m.3mf", edits),
        source_bytes=source,
        service=Slicer(bed=256),
        slicer="orcaslicer",
        model_filename="m.3mf",
        edits=edits,
        plate=1,
        printer_json=None if as_designed else json.dumps({"name": H2D, "printable_area": square(256)}),
        process_json="{}",
        process_values=None,
        filament_jsons=["{}"],
        slots={},
        other_printer=False,
    )

    head = {key: value for key, value in settings_of(model).items() if "clearance" in key}
    if as_designed and says_the_head:
        assert head == {
            "extruder_clearance_height_to_rod": "47.400001525878906",
            "extruder_clearance_max_radius": "96.0",
        }
    else:
        assert head == {}


async def test_a_custom_preset_is_asked_for_what_it_does_not_say():
    """A preset of one's own states what it changes: the rest of the bed is its parent's."""
    from backend.app.services.object_placement import printer_values

    own = {"name": "Mine", "inherits": H2D, "printable_area": square(256), "printable_height": "200"}

    values = await printer_values(Slicer(bed=350), json.dumps(own))

    assert values["name"] == "Mine"
    assert values["printable_area"] == square(350)  # as the stand-in resolves it


# --- A 3MF that is not a project of the slicer: the slicer lays its objects out by itself ----------


def marked(source: bytes, application: str | None) -> bytes:
    """The project with another ``Application`` in its model, or none."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == "3D/3dmodel.model":
                mark = f'<metadata name="Application">{application}</metadata>' if application else ""
                data, count = re.subn(rb'<metadata name="Application">[^<]*</metadata>', mark.encode(), data)
                assert count == 1
            dst.writestr(info, data)
    return out.getvalue()


NOT_ITS_PROJECT = [(None, "bambu_studio"), (None, "orcaslicer"), ("OrcaSlicer-2.5.4", "bambu_studio")]


@pytest.mark.parametrize("application, slicer", NOT_ITS_PROJECT)
async def test_a_move_nobody_would_keep_is_refused(db_session, application, slicer):
    said = await refusal(
        db_session,
        Slicer(),
        marked(project(), application),
        plate=1,
        slicer=slicer,
        object_rotations=[{"instance_index": 0, "translate_x_mm": 5}],
    )

    assert "is not a project of the chosen slicer" in said


@pytest.mark.parametrize("application, slicer", NOT_ITS_PROJECT)
async def test_its_objects_are_turned_wherever_the_file_puts_them(db_session, application, slicer):
    """A CAD file has them around the origin, off every bed: that place is nobody's."""
    sidecar = Slicer()
    source = marked(project([(-5, -5), (400, 0)]), application)

    await cut(db_session, sidecar, source, plate=1, slicer=slicer, object_rotations=[{"instance_index": 0, "z": 90}])

    assert placed(sidecar.calls[0]["model_bytes"])[0][:4] == [0, 1, 0, -1]


async def test_orcaslicer_keeps_the_places_of_its_own_project(db_session):
    sidecar = Slicer()
    source = marked(project(), "OrcaSlicer-2.5.4")

    await cut(
        db_session,
        sidecar,
        source,
        plate=1,
        slicer="orcaslicer",
        object_rotations=[{"instance_index": 0, "translate_x_mm": 5}],
    )

    assert placed(sidecar.calls[0]["model_bytes"])[0][9:] == [55, 50, 0]


@pytest.mark.parametrize("slicer", ["orcaslicer", "bambu_studio"])
async def test_an_object_with_no_room_on_the_new_bed_refuses_the_slice(db_session, slicer):
    """Both slicers would leave it out of the G-code without a word."""
    sidecar = Slicer(bed=256)

    with on_x2d():
        said = await refusal(db_session, sidecar, project([(5, 5), (335, 5)]), plate=1, slicer=slicer)

    assert "object #1 has no room on the bed of the selected printer" in said
    assert sidecar.calls == []


async def test_geometry_that_cannot_be_measured_stops_only_bambu_studio(db_session, monkeypatch):
    from backend.app.services import model_layout

    monkeypatch.setattr(model_layout, "_MAX_LAYOUT_INSTANCES", 0)
    with on_x2d():
        said = await refusal(db_session, Slicer(bed=256), plate=1)
        orca = Slicer(bed=256)
        await cut(db_session, orca, plate=1, slicer="orcaslicer")

    assert "could not be moved onto the selected printer's" in said
    assert len(orca.calls) == 1


async def test_an_edit_and_the_new_bed_come_together(db_session):
    sidecar = Slicer(bed=256)

    with on_x2d():
        await cut(
            db_session,
            sidecar,
            project([(300, 50), (250, 50)]),
            plate=1,
            object_rotations=[{"instance_index": 0, "translate_x_mm": -20}],
        )

    # The edited plate takes 250…290: its middle is 270.
    assert [item[9:11] for item in placed(sidecar.calls[0]["model_bytes"])] == [[138, 123], [108, 123]]


async def test_a_later_plate_is_measured_from_its_place_in_the_project(db_session):
    """Plate 2 of a 350 mm project begins at 420 mm."""
    sidecar = Slicer()
    two_plates = project([(50, 50), (470, 50)], [[(2, 0)], [(2, 1)]])

    await cut(db_session, sidecar, two_plates, plate=2, object_rotations=[{"instance_index": 1, "translate_x_mm": 5}])

    assert placed(sidecar.calls[0]["model_bytes"])[1][9:] == [475, 50, 0]


# --- An arrange forced for another nozzle class (upstream #3945) ----------------------------------


async def test_a_turned_object_keeps_the_retry_of_the_original_layout(db_session):
    sidecar = Slicer(failures=[ARRANGE_FAILED])

    await cut(
        db_session, sidecar, project(model=A1, bed=256), plate=1, object_rotations=[{"instance_index": 0, "z": 90}]
    )

    assert [call["arrange"] for call in sidecar.calls if "filament_map" not in call or call["arrange"] is False][
        -1:
    ] == [False]
    # And comes to the new bed with its plate: 256 mm to 350 mm.
    assert placed(sidecar.calls[-1]["model_bytes"])[0] == [0, 1, 0, -1, 0, 0, 0, 0, 1, 107, 97, 0]


async def test_a_moved_object_is_never_brought_back_by_that_retry(db_session):
    sidecar = Slicer(failures=[ARRANGE_FAILED] * 4)

    with pytest.raises(HTTPException) as refused:
        await cut(
            db_session,
            sidecar,
            project(model=A1, bed=256),
            plate=1,
            object_rotations=[{"instance_index": 0, "translate_x_mm": 5}],
        )

    assert "auto-arranging" in str(refused.value.detail)
    assert all(call["arrange"] for call in sidecar.calls)


@pytest.mark.parametrize("moved", [True, False])
async def test_the_retry_with_the_files_own_settings_keeps_a_move(db_session, moved):
    """The slicer crashed on the presets: the file's own head must not send its by-object plate to an arrange."""
    sidecar = Slicer(failures=["Slicer process failed (exit code 139)"], bed=256)
    source = with_settings(project([(50, 50)], bed=256), extruder_clearance_height_to_rod="47.4")

    _result, embedded = await cut(
        db_session,
        sidecar,
        source,
        slicer="orcaslicer",
        plate=1,
        object_rotations=[{"instance_index": 0, "translate_x_mm": 5 if moved else 0, "z": 90}],
    )

    assert embedded
    sent = settings_of(sidecar.embedded[-1]["model_bytes"])
    assert sent["extruder_clearance_height_to_rod"] == ("47.400001525878906" if moved else "47.4")


async def test_a_turned_object_that_does_not_fit_is_refused_by_that_retry(db_session):
    sidecar = Slicer(failures=[ARRANGE_FAILED] * 4, bed=8)

    said = await refusal(
        db_session,
        sidecar,
        project([(50, 50)], model=A1, bed=256),
        plate=1,
        object_rotations=[{"instance_index": 0, "z": 90}],
    )

    assert "larger than the bed" in said
    assert all(call["arrange"] for call in sidecar.calls)


# --- An STL, which the slicer centres on the bed by itself ----------------------------------------


def box_stl(width: float, depth: float, height: float) -> bytes:
    import trimesh

    mesh = trimesh.creation.box(extents=[width, depth, height])
    mesh.apply_translation([0, 0, height / 2])
    return mesh.export(file_type="stl")


def stl_bounds(data: bytes) -> list[tuple[float, float]]:
    points = [
        struct.unpack_from("<3f", data, 84 + facet * 50 + 12 + corner * 12)
        for facet in range((len(data) - 84) // 50)
        for corner in range(3)
    ]
    return [(round(min(axis), 3), round(max(axis), 3)) for axis in zip(*points, strict=True)]


async def test_a_moved_stl_is_sent_as_a_project_that_says_where_it_stands(db_session):
    """An STL the slicers put in the middle by themselves; told not to, they lose the object."""
    sidecar = Slicer(bed=200)

    await cut(
        db_session,
        sidecar,
        box_stl(80, 40, 10),
        name="box.stl",
        object_rotations=[{"instance_index": 0, "translate_x_mm": 25, "translate_y_mm": -15}],
    )

    [call] = sidecar.calls
    assert call["model_filename"] == "box.3mf"
    with zipfile.ZipFile(io.BytesIO(call["model_bytes"])) as zf:
        model = zf.read("3D/3dmodel.model").decode()
        settings = json.loads(zf.read("Metadata/project_settings.config"))
        parts = zf.read("Metadata/model_settings.config").decode()
    corners = [[float(v) for v in at] for at in re.findall(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"', model)]
    assert len(corners) == 8  # a corner is one point, as when a slicer reads the STL itself
    assert [(min(axis), max(axis)) for axis in zip(*corners, strict=True)] == [(85, 165), (65, 105), (0, 10)]
    assert model.count("<triangle ") == 12
    assert 'key="name" value="box.stl"' in parts
    # The bed of the slice's own printer, or the slicer would move the object once more.
    assert settings["printable_area"] == square(200)
    assert settings["printer_settings_id"] == "Bambu Lab H2D 0.4 nozzle"
    assert settings["filament_settings_id"] == ["Bambu PLA Basic @BBL H2D"]


async def test_a_turned_stl_is_left_to_the_slicers_own_centring(db_session):
    sidecar = Slicer(bed=200)

    await cut(
        db_session, sidecar, box_stl(80, 40, 10), name="box.stl", object_rotations=[{"instance_index": 0, "x": 90}]
    )

    [call] = sidecar.calls
    assert call["model_filename"] == "box.stl"
    (_, _), (_, _), (low, high) = stl_bounds(call["model_bytes"])
    assert (low, high) == (0, 40)


# --- The door, the pictures, the previews ---------------------------------------------------------


@pytest.mark.parametrize(
    "edits",
    [
        [{"instance_index": -1}],
        [{"instance_index": 0, "x": float("inf")}],
        [{"instance_index": 0, "x": 1}, {"instance_index": 0, "y": 1}],
        [{"instance_index": n} for n in range(1001)],
    ],
)
def test_what_is_no_edit_is_refused_up_front(edits):
    with pytest.raises(ValidationError):
        slice_request(object_rotations=edits)


async def test_an_edit_that_changes_nothing_leaves_the_file_alone(db_session):
    """Also without a known bed: there is nothing to check."""
    sidecar = Slicer(bed=None)
    source = project()

    await cut(db_session, sidecar, source, plate=1, object_rotations=[{"instance_index": 0}])

    assert placed(sidecar.calls[0]["model_bytes"]) == placed(source)


async def test_an_already_sliced_file_says_where_to_turn_its_objects(db_session):
    buf = io.BytesIO(project())
    with zipfile.ZipFile(buf, "a") as zf:
        zf.writestr("Metadata/plate_1.gcode", "G0\n")

    with pytest.raises(HTTPException) as refused:
        await cut(db_session, Slicer(), buf.getvalue(), plate=1, object_rotations=[{"instance_index": 0, "z": 90}])

    assert "already sliced" in refused.value.detail


async def test_the_plan_preview_does_not_ask_about_the_placement(db_session):
    """It names nozzles, which no edit changes – and must answer while an object is still off the bed."""
    sidecar = Slicer()

    with slicer_patched(sidecar):
        plan = await library_routes._run_slicer_with_fallback(
            db_session,
            model_bytes=project(),
            model_filename="m.3mf",
            request=slice_request(plate=1, object_rotations=[{"instance_index": 0, "translate_x_mm": 9000}]),
            stop="plan",
        )

    assert plan is not None


@pytest.mark.parametrize(
    "fields, drawn",
    [
        ({}, [2]),
        ({"auto_orient": True}, []),
        ({"auto_arrange": True}, [2]),
    ],
)
async def test_the_picture_of_an_edited_plate_is_drawn_anew(monkeypatch, fields, drawn):
    monkeypatch.setattr(library_routes, "recoloured_plates", lambda *_: [])
    two_plates = project([(50, 50), (470, 50)], [[(2, 0)], [(2, 1)]])
    request = slice_request(plate=0, object_rotations=[{"instance_index": 1, "z": 90}], **fields)

    assert await library_routes._plates_to_redraw(request, b"", two_plates) == drawn


async def test_an_stl_has_no_plate_picture_to_draw_anew(monkeypatch):
    monkeypatch.setattr(library_routes, "recoloured_plates", lambda *_: [])
    request = slice_request(object_rotations=[{"instance_index": 0, "z": 90}])

    assert await library_routes._plates_to_redraw(request, b"", box_stl(1, 1, 1)) == []


async def test_the_refusals_are_said_in_ukrainian(db_session):
    from backend.app.i18n.api_errors import translate_sentence

    off = [{"instance_index": 1, "translate_x_mm": 400}]
    onto = [{"instance_index": 1, "translate_x_mm": -45}]
    missing = [{"instance_index": 7, "z": 1}]
    with on_x2d(), pytest.raises(HTTPException) as refused:
        await cut(db_session, Slicer(bed=256), project([(5, 5), (335, 5)]), plate=1)
    assert "не вистачає місця" in translate_sentence(refused.value.detail, "uk")
    for sidecar, source, edits in (
        (Slicer(), project(), off),
        (Slicer(), project(), onto),
        (Slicer(), project(), missing),
        (Slicer(bed=8), project(), [{"instance_index": 0, "z": 1}]),
        (Slicer(bed=None), project(), onto),
    ):
        with pytest.raises(HTTPException) as refused:
            await cut(db_session, sidecar, source, plate=1, object_rotations=edits)
        said = refused.value.detail
        assert translate_sentence(said, "uk") != said, said
