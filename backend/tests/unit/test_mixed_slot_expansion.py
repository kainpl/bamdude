"""A mix expands to its components on the plate's FINAL slot set; the dialog's rows are physical (G01·Н §6, §9).

The final set is the plate's geometry, its tool changes and the process slots –
of the file, or of the settings the slice runs with – and only then do the
project's mix recipes add their components: a mix in a support interface or an
object's walls prints its components as surely as a mix on an object does.
"""

from __future__ import annotations

import json
import zipfile
from io import BytesIO

from backend.app.services.slicer_3mf_convert import plate_used_slots, substitute_unused_plate_filaments
from backend.app.utils.mixed_filaments import SlotMap
from backend.app.utils.threemf_tools import expand_to_project_slots, extract_project_filaments_from_3mf
from backend.tests._fixtures.mixed_3mf import MixSpec, build, model_settings, project_settings


def _three_and_a_mix(**extra) -> dict:
    """Three physical slots and mix 4 of slots 2 and 3."""
    return project_settings(slots=4, mixes=[MixSpec(slot=4, components="2,3", ratios="0.5,0.5")], extra=extra)


def test_mix_on_object_expands_to_components():
    source = build(project=_three_and_a_mix(), objects={1: 1, 2: 4}, plates={1: [1, 2]})
    assert plate_used_slots(source, 1) == {1, 2, 3, 4}


def test_mix_only_in_global_support_interface_expands():
    """H1: no object prints the mix; the project's support interface does."""
    source = build(
        project=_three_and_a_mix(enable_support="1", support_interface_filament="4"),
        objects={1: 1},
        plates={1: [1]},
    )
    assert plate_used_slots(source, 1) == {1, 2, 3, 4}
    # The settings the slice runs with name it instead: the same expansion.
    assert plate_used_slots(build(project=_three_and_a_mix(), objects={1: 1}), 1, support_slots={4}) == {1, 2, 3, 4}


def test_mix_only_in_object_wall_filament_expands():
    settings = model_settings({1: 1}, {1: [1]}).replace(
        '<metadata key="extruder" value="1"/>',
        '<metadata key="extruder" value="1"/><metadata key="wall_filament" value="4"/>',
    )
    source = build(
        project=_three_and_a_mix(),
        extra_members={"Metadata/model_settings.config": settings},
    )
    assert plate_used_slots(source, 1) == {1, 2, 3, 4}


def test_mix_on_plate_two_only():
    source = build(project=_three_and_a_mix(), objects={1: 1, 2: 4}, plates={1: [1], 2: [2]})
    assert plate_used_slots(source, 1) == {1}
    assert plate_used_slots(source, 2) == {2, 3, 4}


def test_dialog_rows_skip_mix_slots():
    source = build(project=_three_and_a_mix(), objects={1: 4})
    with zipfile.ZipFile(BytesIO(source)) as zf:
        assert [row["slot_id"] for row in extract_project_filaments_from_3mf(zf)] == [1, 2, 3]
        used = [{"slot_id": 4, "type": "PLA", "color": "#7F7F7F", "used_grams": 1.0, "used_meters": 0.3}]
        rows = expand_to_project_slots(zf, used)
    assert [row["slot_id"] for row in rows] == [1, 2, 3]


def _profile(filament_type: str, name: str) -> str:
    return json.dumps({"name": name, "filament_type": [filament_type], "filament_colour": ["#000000"]})


def test_unprinted_component_gets_same_type_anchor():
    """Plate 1 prints slot 1 (PETG) and slot 2 (PLA); mix 5 of slots 2 and 4 prints on plate 2 only.

    Slot 4 is no slot of plate 1. The lowest printed slot is a PETG one: giving
    it to slot 4 would make the PLA mix a mix of PLA and PETG for the CLI's
    check of every mix. It takes the lowest printed PLA one, slot 2; slot 3,
    a component of no mix, takes the lowest printed slot as before.
    """
    project = project_settings(
        slots=5,
        mixes=[MixSpec(slot=5, components="2,4", ratios="0.5,0.5")],
        types=["PETG", "PLA", "PLA", "PLA", "PLA"],
    )
    source = build(project=project, objects={1: 1, 2: 2, 3: 5}, plates={1: [1, 2], 2: [3]})
    items = [
        _profile("PETG", "petg-1"),
        _profile("PLA", "pla-2"),
        _profile("PLA", "pla-3"),
        _profile("PLA", "pla-4"),
    ]
    out = substitute_unused_plate_filaments(source, 1, items)
    assert json.loads(out[0])["name"] == "petg-1"
    assert json.loads(out[1])["name"] == "pla-2"
    assert json.loads(out[2])["name"] == "petg-1"
    assert json.loads(out[3])["name"] == "pla-2"


def test_unprinted_component_without_a_same_type_slot_keeps_its_profile():
    project = project_settings(
        slots=4,
        mixes=[MixSpec(slot=4, components="2,3", ratios="0.5,0.5")],
        types=["PETG", "PLA", "PLA", "PLA"],
    )
    source = build(project=project, objects={1: 1, 2: 4}, plates={1: [1], 2: [2]})
    items = [_profile("PETG", "petg-1"), _profile("PLA", "pla-2"), _profile("PLA", "pla-3")]
    out = substitute_unused_plate_filaments(source, 1, items)
    assert [json.loads(p)["name"] for p in out] == ["petg-1", "pla-2", "pla-3"]


def test_plate_used_slots_through_slot_map():
    """Two slots added before mix 4 of slots 2 and 3: the mix is slicing slot 6; its components keep their numbers."""
    source = build(project=_three_and_a_mix(enable_support="1", support_filament="4"), objects={1: 1, 2: 4})
    slot_map = SlotMap(physical=3, added=2)
    assert plate_used_slots(source, 1, slot_map=slot_map) == {1, 2, 3, 6}
    # Process slots the caller passes are the slice's own numbers already.
    assert plate_used_slots(source, 1, support_slots={6}, slot_map=slot_map) == {1, 2, 3, 6}


def test_process_slots_of_the_file_are_renumbered():
    """The file's own support pick and an object's wall pick name mix 4; with two slots added it is slot 6."""
    from backend.app.api.routes.library import _process_filament_slots

    settings = model_settings({1: 1}, {1: [1]}).replace(
        '<metadata key="extruder" value="1"/>',
        '<metadata key="extruder" value="1"/><metadata key="wall_filament" value="4"/>',
    )
    source = build(
        project=_three_and_a_mix(enable_support="1", support_filament="4"),
        extra_members={"Metadata/model_settings.config": settings},
    )
    assert _process_filament_slots("{}", source, 1, None) == {4}
    assert _process_filament_slots("{}", source, 1, None, SlotMap(physical=3, added=2)) == {6}
    # What the dialog sends is the slice's numbering already.
    assert _process_filament_slots('{"support_filament": "6"}', source, 1, {}, SlotMap(physical=3, added=2)) == {6}
