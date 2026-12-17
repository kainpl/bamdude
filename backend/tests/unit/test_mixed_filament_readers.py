"""The readers of what a plate needs see a mix's components as used (G01·Н spec §6, §8).

A sliced plate that prints a mix lists the mix apart (``<mixed_filament>``) and
its physical components as ``<filament>``; a component may weigh 0 g with no
"used" flag (a 90/10 mix on a small label). A mapping without it fails on the
printer ("Failed to get AMS mapping table"), so every reader that asks whether
a ``<filament>`` is used passes the plate's mix components.
"""

from __future__ import annotations

import ast
from pathlib import Path

from defusedxml import ElementTree as ET

from backend.app.services.dialog_filaments import read_plate_filaments
from backend.app.services.filament_requirements import _used_filaments
from backend.app.services.threemf_capabilities import extract_3mf_capabilities
from backend.app.services.threemf_parser_core import parse_plates_from_3mf
from backend.app.utils.mixed_filaments import plates_mixes
from backend.app.utils.threemf_tools import extract_filament_usage_from_3mf, slice_filament_is_used
from backend.tests._fixtures.mixed_3mf import MixSpec, SlicedPlate, build, open_zip, project_settings

APP = Path(__file__).resolve().parents[2] / "app"


def _sliced_mix_plate() -> bytes:
    """Plate 1 prints mix 3 of slots 1 and 2; slot 2 weighs 0 g with no flags (M4c output)."""
    return build(
        project=project_settings(
            slots=3,
            mixes=[MixSpec(slot=3, components="1,2", ratios="0.9,0.1")],
            colours=["#00AEEF", "#EC008C", "#7F57BD"],
        ),
        sliced=[SlicedPlate(index=1, filaments=[(1, 4.97), (2, 0.0)], mixes=[(3, "PLA", "#7F57BD", "1,2")])],
    )


def test_component_with_zero_grams_is_used(tmp_path):
    data = _sliced_mix_plate()
    zf = open_zip(data)
    root = ET.fromstring(zf.read("Metadata/slice_info.config"))
    plate = root.find("plate")
    second = plate.find("filament[@id='2']")

    assert slice_filament_is_used(second, 0.0, mix_components=frozenset({1, 2})) is True
    assert slice_filament_is_used(second, 0.0, mix_components=frozenset()) is False

    assert [f["slot_id"] for f in _used_filaments(plate, {})] == [1, 2]
    usage = {u["slot_id"]: u for u in extract_filament_usage_from_3mf(zf, 1)}
    assert usage[2]["slicer_used"] is True
    assert [f["slot_id"] for f in parse_plates_from_3mf(zf)[0]["filaments"]] == [1, 2]

    path = tmp_path / "mix.3mf"
    path.write_bytes(data)
    assert [f["slot_id"] for f in read_plate_filaments(path, 1, False).filaments] == [1, 2]


def test_every_used_reader_passes_mix_components():
    """Every call of ``slice_filament_is_used`` in the app names the plate's mix components."""
    offenders = []
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if name != "slice_filament_is_used":
                continue
            if not any(keyword.arg == "mix_components" for keyword in node.keywords):
                offenders.append(f"{path.relative_to(APP)}:{node.lineno}")
    assert offenders == []


def test_plate_without_mix_shows_none():
    """A multi-plate sliced file: plate 1 prints no mix and shows none, never plate 2's."""
    data = build(
        project=project_settings(slots=3, mixes=[MixSpec(slot=3, components="1,2", ratios="0.2,0.8")]),
        sliced=[
            SlicedPlate(index=1, filaments=[(1, 2.0)]),
            SlicedPlate(index=2, filaments=[(1, 0.7), (2, 2.9)], mixes=[(3, "PLA", "#7F57BD", "1,2")]),
        ],
    )
    answer = plates_mixes(data, [1, 2])
    assert answer[1] == []
    assert [mix["slot"] for mix in answer[2]] == [3]
    assert answer[2][0]["ratios"] == [0.2, 0.8]


def test_unsliced_plate_mixes_follow_the_plate_objects():
    data = build(
        project=project_settings(slots=4, mixes=[MixSpec(slot=3, components="1,2"), MixSpec(slot=4, components="2,1")]),
        objects={1: 3, 2: 1},
        plates={1: [1], 2: [2]},
    )
    answer = plates_mixes(data, [1, 2])
    assert [mix["slot"] for mix in answer[1]] == [3]
    assert answer[2] == []


def test_a_file_without_mixes_answers_nothing():
    assert plates_mixes(build(project=project_settings(slots=2), objects={1: 1}), [1]) == {}
    assert plates_mixes(b"not a zip", [1]) == {}


def test_requirements_rows_are_physical_and_list_mixes(tmp_path):
    path = tmp_path / "mix.3mf"
    path.write_bytes(_sliced_mix_plate())
    printing = read_plate_filaments(path, 1, False)
    assert [row["slot_id"] for row in printing.filaments] == [1, 2]
    assert [mix["slot"] for mix in printing.mixed_filaments] == [3]
    assert printing.project_mixes == []

    answer = read_plate_filaments(path, 1, True)
    assert [mix["slot"] for mix in answer.mixed_filaments] == [3]
    assert [mix["slot"] for mix in answer.project_mixes] == [3]
    assert answer.physical_slots == 2
    assert answer.mixes_follow_physical is True
    assert answer.variable_layer_height is False


def _object_on_mix(sliced: bool) -> bytes:
    """Slot 1 unused, mix 4 of slots 2 and 3; the plate's object prints with the mix."""
    return build(
        project=project_settings(slots=4, mixes=[MixSpec(slot=4, components="2,3")]),
        objects={1: 4},
        sliced=[SlicedPlate(index=1, filaments=[(2, 3.0), (3, 0.0)], mixes=[(4, "PLA", "#7F57BD", "2,3")])]
        if sliced
        else None,
    )


def test_slice_dialog_rows_of_a_geometry_mix_are_used(tmp_path):
    """The rows of the filaments a plate's mix is made of are the plate's – sliced file or not (§6, §9)."""
    for sliced in (False, True):
        path = tmp_path / f"object_on_mix_{sliced}.3mf"
        path.write_bytes(_object_on_mix(sliced))
        answer = read_plate_filaments(path, 1, True)
        assert [(row["slot_id"], row["used_in_plate"]) for row in answer.filaments] == [
            (1, False),
            (2, True),
            (3, True),
        ], sliced
        assert answer.needs_preview is False


def _support_mix_and_object_mix() -> bytes:
    """Mix 4 (2,3) is the file's support filament; plate 1's object prints slot 1, plate 2's mix 5 (1,3)."""
    return build(
        project=project_settings(
            slots=5,
            mixes=[MixSpec(slot=4, components="2,3"), MixSpec(slot=5, components="1,3")],
            extra={"enable_support": "1", "support_filament": "4"},
        ),
        objects={1: 1, 2: 5},
        plates={1: [1], 2: [2]},
    )


def test_slice_dialog_is_told_the_mixes_the_plates_geometry_prints(tmp_path):
    """The Slice dialog lays its own process slots over the geometry (§6, §9): the file's support mix is the
    plate's as designed (``mixed_filaments``), never its geometry's (``model_mixes``)."""
    path = tmp_path / "support_mix.3mf"
    path.write_bytes(_support_mix_and_object_mix())

    answer = read_plate_filaments(path, 1, True)
    assert [mix["slot"] for mix in answer.mixed_filaments] == [4]
    assert answer.model_mixes == []
    assert read_plate_filaments(path, 2, True).model_mixes == [5]
    # The Print dialog is not asked.
    assert read_plate_filaments(path, 1, False).model_mixes is None


def test_a_plate_of_unknown_geometry_is_left_to_its_mixes_as_designed(tmp_path):
    """A sliced plate whose objects name no slot: its geometry is unknown, so the dialog reads its mixes."""
    path = tmp_path / "unknown.3mf"
    path.write_bytes(_sliced_mix_plate())
    answer = read_plate_filaments(path, 1, True)
    assert answer.model_mixes is None
    assert [mix["slot"] for mix in answer.mixed_filaments] == [3]
    # A project without mixes answers nothing.
    plain = tmp_path / "plain.3mf"
    plain.write_bytes(build(project=project_settings(slots=2), objects={1: 1}))
    assert read_plate_filaments(plain, 1, True).model_mixes is None


def test_an_empty_plate_prints_no_mix(tmp_path):
    """A plate the file places no object on prints nothing – not every mix of the project (review r3, N2)."""
    data = build(
        project=project_settings(
            slots=4, mixes=[MixSpec(slot=4, components="2,3")], extra={"enable_support": "1", "support_filament": "4"}
        ),
        objects={1: 4},
        plates={1: [1], 2: []},
    )
    assert {plate: [mix["slot"] for mix in mixes] for plate, mixes in plates_mixes(data, [1, 2]).items()} == {
        1: [4],
        2: [],
    }
    path = tmp_path / "empty_plate.3mf"
    path.write_bytes(data)
    answer = read_plate_filaments(path, 2, True)
    assert answer.model_mixes == []
    assert answer.mixed_filaments == []


def test_a_print_job_without_its_model_keeps_the_plates_mixes(tmp_path):
    """Bambu Studio's print-job 3MF carries every plate but no object (``SaveStrategy::SkipModel``): its geometry
    is unknown, so the Slice dialog reads the plate's ``<mixed_filament>`` (review r4, F2)."""
    path = tmp_path / "print_job.3mf"
    path.write_bytes(
        build(
            project=project_settings(slots=3, mixes=[MixSpec(slot=3, components="1,2")]),
            objects={},
            plates={1: []},
            sliced=[SlicedPlate(index=1, filaments=[(1, 4.97), (2, 0.0)], mixes=[(3, "PLA", "#7F57BD", "1,2")])],
        )
    )
    answer = read_plate_filaments(path, 1, True)
    assert answer.model_mixes is None
    assert [mix["slot"] for mix in answer.mixed_filaments] == [3]


def test_requirements_say_when_the_project_has_a_variable_layer_height(tmp_path):
    path = tmp_path / "vlh.3mf"
    path.write_bytes(
        build(
            project=project_settings(slots=3, mixes=[MixSpec(slot=3, components="1,2")]),
            objects={1: 3},
            extra_members={"Metadata/layer_heights_profile.txt": "object_id=1|0.2,0.2,4,0.1"},
        )
    )
    assert read_plate_filaments(path, 1, True).variable_layer_height is True


def test_viewer_colour_of_object_on_mix_is_the_mix_colour(tmp_path):
    """The viewer colours an object on slot 3 from ``filament_colors[2]`` – the mix, never the default green."""
    sliced_only = tmp_path / "sliced.3mf"
    sliced_only.write_bytes(
        build(sliced=[SlicedPlate(index=1, filaments=[(1, 1.0), (2, 1.0)], mixes=[(3, "PLA", "#7F57BD", "1,2")])])
    )
    assert extract_3mf_capabilities(primary_path=sliced_only).filament_colors[2] == "#7F57BD"

    project = tmp_path / "project.3mf"
    project.write_bytes(_sliced_mix_plate())
    assert extract_3mf_capabilities(primary_path=project).filament_colors[2] == "#7F57BD"


def test_zero_gram_component_is_not_known_unused():
    """Nozzle routing keeps a mix component even at 0 g (``_known_unused_filament``)."""
    from backend.app.utils.threemf_tools import _known_unused_filament

    plate = ET.fromstring('<plate><filament id="2" used_g="0"/><mixed_filament id="3" components="1,2"/></plate>')
    assert _known_unused_filament(plate.find("filament"), frozenset({1, 2})) is False
    assert _known_unused_filament(plate.find("filament"), frozenset()) is True
