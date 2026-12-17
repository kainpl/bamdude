"""The one reader of Bambu Studio's mixed filaments (G01·Н, spec §6, §13).

A mix is a project slot nothing is loaded for; its physical components print.
These tests build 3MFs by hand in the format Bambu Studio 02.09.02.62 writes
(``backend/tests/_fixtures/mixed_3mf.py``) and check the reader, the remap
formula the dialog shares with the backend, and that no damaged file raises.
"""

from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from defusedxml import ElementTree as ET

from backend.app.utils.mixed_filaments import (
    Mix,
    SlotMap,
    command_slot_count,
    mix_dict,
    mixed_slots,
    mixes_follow_physical,
    physical_slot_count,
    plate_mix_components,
    plate_mixes,
    project_mixes,
    project_slot_count,
    with_mix_components,
)
from backend.tests._fixtures.mixed_3mf import MixSpec, SlicedPlate, build, open_zip, project_settings

REPO = Path(__file__).resolve().parents[3]


def _three_slots(mix: MixSpec, **kwargs) -> zipfile.ZipFile:
    return open_zip(build(project=project_settings(slots=3, mixes=[mix], **kwargs)))


def test_project_mixes_reads_studio_keys():
    zf = _three_slots(
        MixSpec(
            slot=3,
            components="1,2",
            ratios="0.2000,0.8000",
            gradient=True,
            gradient_range="0.9000,0.1000",
            curve="0,0.2|1,0.8",
            per_part=True,
            colour_type="1",
        ),
        colours=["#00AEEF", "#EC008C", "#7F57BD"],
    )
    assert project_mixes(zf) == (
        Mix(
            slot=3,
            type="PLA",
            colour="#7F57BD",
            components=(1, 2),
            ratios=(0.2, 0.8),
            gradient=(0.9, 0.1),
            curve="0,0.2|1,0.8",
            per_part=True,
            colour_type="1",
        ),
    )
    assert mixed_slots(zf) == frozenset({3})


def test_a_gradient_without_a_range_is_studios_default():
    """``ToolOrdering``: a gradient slot with no usable range runs 0.10 → 0.90."""
    zf = _three_slots(MixSpec(slot=3, components="1,2", ratios="0.5,0.5", gradient=True))
    assert project_mixes(zf)[0].gradient == (0.1, 0.9)


def test_a_gradient_of_three_components_is_none():
    """Studio runs a gradient only for two components."""
    zf = open_zip(build(project=project_settings(slots=4, mixes=[MixSpec(slot=4, components="1,2,3", gradient=True)])))
    assert project_mixes(zf)[0].gradient is None


def test_short_filament_colour_counts_by_settings_id():
    """M8: a project the CLI exports from an STL has one ``filament_colour`` for three slots."""
    zf = _three_slots(MixSpec(slot=3, components="1,2"), colours=["#FFFFFF"])
    assert project_slot_count(zf) == 3
    assert physical_slot_count(zf) == 2
    assert project_mixes(zf)[0].colour == ""


def test_damaged_mix_is_read_not_raised():
    zf = open_zip(
        build(
            project=project_settings(
                slots=4,
                mixes=[
                    MixSpec(slot=3, components="1,9", ratios="0.3,0.3,0.4", curve="x"),
                    MixSpec(slot=4, components="a,b", ratios="nope"),
                ],
            )
        )
    )
    third, fourth = project_mixes(zf)
    assert third.components == (1, 9)
    assert third.ratios == ()
    assert third.curve == "x"
    assert fourth.components == ()
    assert fourth.ratios == ()


@pytest.mark.parametrize(
    "members",
    [
        {"Metadata/project_settings.config": "{not json"},
        {"Metadata/project_settings.config": json.dumps(["a", "list"])},
        {"Metadata/project_settings.config": json.dumps({"filament_is_mixed": "1"})},
        {
            "Metadata/slice_info.config": "<!DOCTYPE x [<!ENTITY a 'b'>]><config>&a;</config>",
            "Metadata/plate_1.gcode": ";",
        },
        {},
    ],
)
def test_unreadable_projects_have_no_mixes(members):
    zf = open_zip(build(extra_members=members))
    assert project_mixes(zf) == ()
    assert mixed_slots(zf) == frozenset()
    assert plate_mixes(zf, 1, None) == ()
    assert mixes_follow_physical(zf) is True


def test_not_a_zip_has_no_slot_count(tmp_path):
    path = tmp_path / "broken.3mf"
    path.write_bytes(b"not a zip")
    assert command_slot_count(path) is None


def test_slot_counts_are_none_without_settings_ids():
    zf = open_zip(build(project={"filament_colour": ["#FFFFFF"]}))
    assert project_slot_count(zf) is None
    assert physical_slot_count(zf) is None


def test_sliced_plate_mixes_do_not_fall_back_to_other_plates():
    project = project_settings(slots=3, mixes=[MixSpec(slot=3, components="1,2", ratios="0.2,0.8")])
    zf = open_zip(
        build(
            project=project,
            sliced=[
                SlicedPlate(index=1, filaments=[(1, 2.0)]),
                SlicedPlate(index=2, filaments=[(1, 0.7), (2, 2.9)], mixes=[(3, "PLA", "#7F57BD", "1,2")]),
            ],
        )
    )
    assert plate_mixes(zf, 1, None) == ()
    assert plate_mixes(zf, 3, None) == ()
    (mix,) = plate_mixes(zf, 2, None)
    assert (mix.slot, mix.components, mix.ratios, mix.colour) == (3, (1, 2), (0.2, 0.8), "#7F57BD")


def test_sliced_plate_mix_without_a_project_recipe_keeps_the_entry():
    zf = open_zip(
        build(
            project=project_settings(slots=2),
            sliced=[SlicedPlate(index=1, filaments=[(1, 1.0)], mixes=[(3, "PLA", "#123456", "1,2")])],
        )
    )
    (mix,) = plate_mixes(zf, 1, None)
    assert (mix.slot, mix.components, mix.colour, mix.ratios) == (3, (1, 2), "#123456", ())


def test_unsliced_plate_mixes_follow_printed_slots():
    zf = open_zip(
        build(
            project=project_settings(
                slots=4, mixes=[MixSpec(slot=3, components="1,2"), MixSpec(slot=4, components="2,1")]
            )
        )
    )
    assert [mix.slot for mix in plate_mixes(zf, 1, {1, 3})] == [3]
    assert [mix.slot for mix in plate_mixes(zf, 1, None)] == [3, 4]
    assert plate_mixes(zf, 1, {1, 2}) == ()


def test_mixes_follow_physical_false_for_physical_after_mix():
    """M7: the CLI slices a physical slot after a mix; Studio never writes one."""
    after = open_zip(build(project=project_settings(slots=3, mixes=[MixSpec(slot=2, components="1,3")])))
    assert mixes_follow_physical(after) is False
    before = _three_slots(MixSpec(slot=3, components="1,2"))
    assert mixes_follow_physical(before) is True
    assert mixes_follow_physical(open_zip(build(project=project_settings(slots=2)))) is True


def test_with_mix_components_adds_only_printed_mixes():
    mixes = (
        Mix(3, "PLA", "", (1, 2), (), None, "", False, ""),
        Mix(4, "PLA", "", (2, 5), (), None, "", False, ""),
    )
    assert with_mix_components({3}, mixes) == {1, 2, 3}
    assert with_mix_components({1}, mixes) == {1}


def test_plate_mix_components_reads_one_plate():
    plate = ET.fromstring(
        '<plate><mixed_filament id="3" components="1,2"/><mixed_filament id="4" components="2,x"/>'
        '<mixed_filament id="5" components="4"/></plate>'
    )
    assert plate_mix_components(plate) == frozenset({1, 2, 4})


def test_command_slot_count_only_for_a_file_with_mixes(tmp_path):
    mixed = tmp_path / "mixed.3mf"
    mixed.write_bytes(build(project=project_settings(slots=3, mixes=[MixSpec(slot=3, components="1,2")])))
    plain = tmp_path / "plain.3mf"
    plain.write_bytes(build(project=project_settings(slots=3)))
    assert command_slot_count(mixed) == 3
    assert command_slot_count(plain) is None


def test_mix_dict_is_the_api_shape():
    mix = Mix(3, "PLA", "#7F57BD", (1, 2), (0.2, 0.8), (0.9, 0.1), "0,0.2|1,0.8", True, "1")
    assert mix_dict(mix) == {
        "slot": 3,
        "type": "PLA",
        "colour": "#7F57BD",
        "components": [1, 2],
        "ratios": [0.2, 0.8],
        "gradient": [0.9, 0.1],
        "curve": "0,0.2|1,0.8",
        "per_part": True,
    }
    assert mix_dict(Mix(3, "PLA", "", (1, 2), (), None, "", False, ""))["ratios"] is None


def test_slot_map_vectors_match_the_shared_file():
    """One map, the dialog's and the backend's: the same vectors drive both tests."""
    cases = json.loads((REPO / "frontend/src/__tests__/fixtures/slotMapVectors.json").read_text(encoding="utf-8"))
    assert cases
    for case in cases:
        slot_map = SlotMap(case["physical"], case["added"])
        assert slot_map.new(case["old"]) == case["new"], case
        assert slot_map.old(case["new"]) == case["old"], case


def test_slot_map_old_to_new_is_studio_formula():
    assert SlotMap(2, 1).old_to_new(4) == [1, 2, 4, 5]
    assert SlotMap(3, 0).old_to_new(3) == [1, 2, 3]


def test_slot_map_old_of_an_added_slot_is_none():
    slot_map = SlotMap(2, 2)
    assert slot_map.old(3) is None
    assert slot_map.old(4) is None
    assert slot_map.old(5) == 3


def test_slot_map_renumbers_a_mix():
    mix = Mix(3, "PLA", "", (1, 2), (0.5, 0.5), None, "", False, "")
    moved = SlotMap(2, 1).renumbered(mix)
    assert (moved.slot, moved.components) == (4, (1, 2))


def test_reader_takes_bytes_through_an_open_zip():
    data = build(project=project_settings(slots=3, mixes=[MixSpec(slot=3, components="1,2")]))
    with zipfile.ZipFile(BytesIO(data)) as zf:
        assert project_slot_count(zf) == 3
