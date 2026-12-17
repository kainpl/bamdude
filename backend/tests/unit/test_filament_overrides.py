"""A slot's filament settings in the slice (G01·Н §12, upstream #3878).

A filament profile of a dual-nozzle printer holds a value per variant
(H2D PLA: ``filament_max_volumetric_speed`` 25 / 40 / 40 for Standard, High
Flow and E3D High Flow). A typed value goes only into the variant(s) the slot
can print with by the nozzle plan of this slice; Studio edits variant by
variant too.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from pydantic import ValidationError

from backend.app.services.filament_overrides import (
    DesignValue,
    apply_filament_overrides,
    slot_flows,
    slot_sides,
    variant_indices,
)
from backend.app.services.slice_nozzle_plan import MapDecision, NozzlePlan
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2D_VALUES, X2D_VALUES

H2D_PLA = {
    "name": "Bambu PLA Basic @BBL H2D",
    "filament_type": ["PLA"],
    "filament_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow", "Direct Drive E3D High Flow"],
    "filament_max_volumetric_speed": ["25", "40", "40"],
    "filament_retraction_length": ["0.4", "0.4", "1"],
    "nozzle_temperature": ["220", "220", "220"],
    "fan_max_speed": ["80"],
    "filament_vendor": ["Bambu Lab"],
    "compatible_printers": ["Bambu Lab H2D 0.4 nozzle"],
    "inherits": "Bambu PLA Basic @base",
}
STUB = json.dumps({"inherits": "Bambu PLA Basic @BBL H2D"})
SCHEMA = frozenset(H2D_PLA) | {"filament_z_hop", "filament_wipe"}


def written(result: tuple[str, list[str]]) -> dict:
    return json.loads(result[0])


def decision(sent, *, retry=None, retry_allowed=False) -> MapDecision:
    return MapDecision(
        sent=sent,
        steps=frozenset(),
        closed=frozenset(),
        retry=retry,
        retry_allowed=retry_allowed,
        embedded_retry_allowed=True,
        log=(),
    )


def test_variant_of_a_fixed_side_only():
    variants = variant_indices(H2D_PLA, H2D_VALUES, frozenset({1}), {1: "Standard", 2: "High Flow"})
    assert variants == [0]
    profile = written(apply_filament_overrides(STUB, {"filament_max_volumetric_speed": 22}, variants, SCHEMA, H2D_PLA))
    # 22 typed against the Standard 25 never cuts High Flow's 40.
    assert profile["filament_max_volumetric_speed"] == ["22", "40", "40"]
    assert profile["inherits"] == "Bambu PLA Basic @BBL H2D"
    # The right side on High Flow: its variant alone.
    assert variant_indices(H2D_PLA, H2D_VALUES, frozenset({2}), {1: "Standard", 2: "High Flow"}) == [1]


def test_unfixed_side_writes_every_possible_variant():
    # No side fixed, each side's flow named: the variants of both.
    assert variant_indices(H2D_PLA, H2D_VALUES, None, {1: "Standard", 2: "High Flow"}) == [0, 1]
    # No flow named: every variant either side can take.
    assert variant_indices(H2D_PLA, H2D_VALUES, None, {}) == [0, 1, 2]
    # A side fixed, its flow not named: every variant of that side.
    assert variant_indices(H2D_PLA, H2D_VALUES, frozenset({1}), {}) == [0, 1, 2]
    # X2D's right side is a Bowden: a Direct Drive variant is not its.
    x2d_pla = {
        **H2D_PLA,
        "filament_extruder_variant": ["Direct Drive Standard", "Bowden Standard", "Bowden High Flow"],
    }
    assert variant_indices(x2d_pla, X2D_VALUES, frozenset({2}), {2: "Standard"}) == [1]
    assert variant_indices(x2d_pla, X2D_VALUES, frozenset({2}), {}) == [1, 2]


def test_retry_on_another_map_adds_its_sides():
    plan = NozzlePlan(
        flow=("Standard", "High Flow"), maps={1: decision((1, 2), retry=(2, 2), retry_allowed=True)}, log=()
    )
    assert slot_sides(plan, 1) == frozenset({1, 2})
    assert slot_sides(plan, 2) == frozenset({2})
    assert slot_flows(plan) == {1: "Standard", 2: "High Flow"}
    # A usual H2D slice: the spool placed the side, the retry goes without a map – every side.
    usual = NozzlePlan(flow=None, maps={1: decision((2,), retry=None, retry_allowed=True)}, log=())
    assert slot_sides(usual, 1) is None
    assert variant_indices(H2D_PLA, H2D_VALUES, slot_sides(usual, 1), slot_flows(usual)) == [0, 1, 2]
    # A side a person picked: no retry, its variant only.
    pinned = NozzlePlan(flow=("Standard", "High Flow"), maps={1: decision((2,))}, log=())
    assert slot_sides(pinned, 1) == frozenset({2})
    # A slice of all plates whose plates put the slot on different sides: each of them.
    per_plate = NozzlePlan(flow=None, maps={1: decision((1,)), 2: decision((2,))}, log=())
    assert slot_sides(per_plate, 1) == frozenset({1, 2})
    # No map sent: the slicer's map mode picks the side.
    assert slot_sides(NozzlePlan(flow=None, maps={1: decision(None)}, log=()), 1) is None
    assert slot_sides(None, 1) is None


def test_single_variant_profile_takes_the_value():
    single = {"filament_extruder_variant": ["Direct Drive Standard"], "filament_max_volumetric_speed": ["21"]}
    assert variant_indices(single, H2D_VALUES, frozenset({1}), {1: "High Flow"}) is None
    profile = written(apply_filament_overrides(STUB, {"filament_max_volumetric_speed": "18.5"}, None, SCHEMA, single))
    assert profile["filament_max_volumetric_speed"] == ["18.5"]
    # A key that is no variant key (one entry for every variant) is written whole.
    profile = written(apply_filament_overrides(STUB, {"fan_max_speed": 90}, [1], SCHEMA, H2D_PLA))
    assert profile["fan_max_speed"] == ["90"]


def test_refused_and_read_only_keys():
    from backend.tests.integration.test_slice_nozzle_plan_route import slice_request

    with pytest.raises(ValidationError, match="names a program or plugin"):
        slice_request(filament_overrides=[{"filament_plugin_config_overrides": "x"}])
    with pytest.raises(ValidationError, match="names a program or plugin"):
        slice_request(filament_overrides=[None, {"post_process": "rm -rf /"}], filaments=2)
    values = {
        "filament_type": "PETG",
        "filament_vendor": "Me",
        "impact_strength_z": "3",
        "compatible_printers": "x",
        "inherits": "Generic PLA",
        "no_such_setting": "1",
        "nozzle_temperature": {"a": 1},
        "fan_max_speed": None,
        "post_process": "rm -rf /",
        "Bad Key": "1",
        "nozzle_temperature_initial_layer": 230,
    }
    schema = SCHEMA | {"impact_strength_z", "nozzle_temperature_initial_layer", "post_process"}
    text, warnings = apply_filament_overrides(STUB, values, [0], schema, H2D_PLA)
    profile = json.loads(text)
    assert profile == {"inherits": "Bambu PLA Basic @BBL H2D", "nozzle_temperature_initial_layer": ["230"]}
    joined = "\n".join(warnings)
    for key in ("filament_type", "filament_vendor", "impact_strength_z", "compatible_printers", "inherits"):
        assert f"{key}: read only" in joined
    assert "no_such_setting: unknown" in joined
    assert "nozzle_temperature: not a value" in joined
    assert "fan_max_speed: not a value" in joined
    assert "post_process: names a program or plugin" in joined
    assert "'Bad Key': unknown" in joined


def test_override_option_left_empty_is_not_overridden():
    profile = written(
        apply_filament_overrides(
            STUB, {"filament_retraction_length": None, "filament_z_hop": "nil"}, [1], SCHEMA, H2D_PLA
        )
    )
    assert profile["filament_retraction_length"] == ["0.4", "nil", "1"]
    assert profile["filament_z_hop"] == ["nil"]
    # A value typed after the third state is the override again.
    profile = written(apply_filament_overrides(STUB, {"filament_retraction_length": 0.8}, [1], SCHEMA, H2D_PLA))
    assert profile["filament_retraction_length"] == ["0.4", "0.8", "1"]


def _project(config: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/project_settings.config", json.dumps(config))
    return buffer.getvalue()


DUAL_PROJECT = {
    "filament_settings_id": ["Bambu PLA Basic @BBL H2D", "Bambu PETG HF @BBL H2D"],
    "different_settings_to_system": ["wall_loops", "nozzle_temperature", "filament_max_volumetric_speed", ""],
    "nozzle_temperature": ["230", "250"],
    # One entry per (filament, variant), laid out by filament_self_index.
    "filament_self_index": ["1", "1", "2", "2"],
    "filament_extruder_variant": [
        "Direct Drive Standard",
        "Direct Drive High Flow",
        "Direct Drive Standard",
        "Direct Drive High Flow",
    ],
    "filament_max_volumetric_speed": ["20", "35", "16", "28"],
    "wall_loops": "3",
}


def test_design_values_read_from_the_original_through_the_map():
    from backend.app.services.design_settings import extract_design_filament_overrides

    offered = extract_design_filament_overrides(_project(DUAL_PROJECT))
    assert sorted(offered) == [1, 2]
    [temperature] = offered[1]
    assert (temperature.key, temperature.value, temperature.by_variant) == ("nozzle_temperature", "230", {})
    [speed] = offered[2]
    assert speed.key == "filament_max_volumetric_speed" and speed.value == "16"
    assert speed.by_variant == {"Direct Drive Standard": "16", "Direct Drive High Flow": "28"}
    # By variant name into the variants the slot prints with; the file's first where it names none.
    design = DesignValue(speed.value, speed.by_variant)
    profile = written(apply_filament_overrides(STUB, {speed.key: design}, [1, 2], SCHEMA, H2D_PLA))
    assert profile["filament_max_volumetric_speed"] == ["25", "28", "16"]
    # A file without the layout, or not a project: nothing offered.
    assert extract_design_filament_overrides(_project({**DUAL_PROJECT, "different_settings_to_system": ["", ""]})) == {}
    assert extract_design_filament_overrides(b"not a zip") == {}


def test_typed_values_are_recorded_for_studio():
    from backend.app.services.design_settings import record_filament_changes

    data = _project(DUAL_PROJECT)
    recorded = record_filament_changes(data, {1: {"nozzle_temperature", "filament_max_volumetric_speed"}, 2: set()})
    with zipfile.ZipFile(io.BytesIO(recorded)) as zf:
        config = json.loads(zf.read("Metadata/project_settings.config"))
    assert config["different_settings_to_system"] == [
        "wall_loops",
        "nozzle_temperature;filament_max_volumetric_speed",
        "filament_max_volumetric_speed",
        "",
    ]
    assert record_filament_changes(data, {}) is data
    # A slot the file does not have, or a key its config lacks: nothing to mark.
    assert record_filament_changes(data, {3: {"nozzle_temperature"}, 2: {"no_such_key"}}) == data


def test_plan_preview_names_the_sides_a_typed_value_goes_to():
    """The Filament tab shows a variant's value by the sides the slice writes into (§12):
    the preview says them from the same function the slice asks, ``slot_sides``."""
    from dataclasses import replace

    from backend.app.api.routes.library import _plan_preview

    def preview(*decisions: MapDecision, flow=("Standard", "High Flow")):
        maps = {plate: replace(d, reasons=("spool", "person")) for plate, d in enumerate(decisions, start=1)}
        return _plan_preview(NozzlePlan(flow=flow, maps=maps, log=())).filaments

    # A side a person picked: no retry with another map, that side only.
    pinned = preview(decision((2, 1)))
    assert [f.sides for f in pinned] == [[2], [1]]
    # The spool decided and a retry without a map is allowed: any side (the slicer may pick).
    usual = preview(decision((2, 1), retry=None, retry_allowed=True))
    assert [f.sides for f in usual] == [None, None]
    # A retry on the plate's own map adds its sides.
    retry = preview(decision((1, 2), retry=(2, 2), retry_allowed=True))
    assert [f.sides for f in retry] == [[1, 2], [2]]
    # All plates, each its own map: every side the slot takes on any of them.
    assert [f.sides for f in preview(decision((1, 1)), decision((2, 1)))] == [[1, 2], [1]]
    # No map sent: the slicer's map mode picks.
    assert [f.sides for f in preview(decision(None))] == [None, None]
