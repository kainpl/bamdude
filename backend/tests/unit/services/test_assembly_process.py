import json
from copy import deepcopy

import pytest
from platenest import Zone
from pydantic import ValidationError

from backend.app.schemas.assembly_process import AssemblyProcessOverrides
from backend.app.services.assembly import settings as assembly_settings
from backend.app.services.assembly.presets import FlatPreset
from backend.app.services.assembly.settings import (
    LayerHeightLimitsUnknown,
    LayerHeightOutOfRange,
    ProcessValueUnsupported,
    compose_project_settings,
    layer_limits,
)
from backend.app.services.assembly.zone import reserve_brim, reserve_overridden_brim


def preset(slot, values):
    return FlatPreset(slot, slot, values, "base", ())


def test_overrides_preserve_machine_and_material_and_design_intent():
    machine = preset(
        "printer",
        {
            "min_layer_height": ["0.08"],
            "max_layer_height": ["0.28"],
            "nozzle_diameter": ["0.4"],
            "machine_max_acceleration_x": ["10000"],
        },
    )
    process = preset("process", {"layer_height": "0.2", "wall_loops": "3", "sparse_infill_density": "10%"})
    filament = preset("filament", {"nozzle_temperature": ["245"]})
    original = deepcopy(process.flat)
    overrides = AssemblyProcessOverrides(layer_height=0.12, sparse_infill_density=15, enable_support=False).model_dump(
        exclude_none=True
    )
    result = json.loads(
        compose_project_settings(
            process, filament, machine, nozzle=1, nozzle_count=1, bed_type="Textured PEI Plate", overrides=overrides
        )
    )
    assert result["layer_height"] == "0.12"
    assert result["sparse_infill_density"] == "15.0%"
    assert result["enable_support"] == "0"
    assert result["wall_loops"] == "3"
    assert result["nozzle_temperature"] == ["245"]
    assert result["curr_bed_type"] == "Textured PEI Plate"
    assert "layer_height" in result["different_settings_to_system"][0]
    assert process.flat == original


def test_machine_bounds_use_selected_nozzle_and_unknown_is_not_accepted():
    machine = preset("printer", {"min_layer_height": ["0.08", "0.12"], "max_layer_height": ["0.28", "0.48"]})
    process, filament = preset("process", {}), preset("filament", {})
    with pytest.raises(LayerHeightOutOfRange) as error:
        compose_project_settings(process, filament, machine, nozzle=2, nozzle_count=2, overrides={"layer_height": 0.08})
    assert (error.value.minimum, error.value.maximum, error.value.value) == (0.12, 0.48, 0.08)
    with pytest.raises(LayerHeightLimitsUnknown):
        compose_project_settings(
            process, filament, preset("printer", {}), nozzle=1, nozzle_count=1, overrides={"layer_height": 0.12}
        )


@pytest.mark.parametrize("said", [{}, {"max_layer_height": ["0"]}], ids=["absent", "zero"])
def test_no_maximum_is_eight_tenths_of_the_nozzle(said):
    assert layer_limits({"min_layer_height": ["0.08"], "nozzle_diameter": ["0.4"], **said}, 1) == (0.08, 0.32)


@pytest.mark.parametrize("said", [{"min_layer_height": "nil"}, {"max_layer_height": []}, {"min_layer_height": None}])
def test_a_limit_that_is_no_number_is_unknown(said):
    with pytest.raises(LayerHeightLimitsUnknown):
        layer_limits({"min_layer_height": ["0.08"], "max_layer_height": ["0.28"], **said}, 1)


def test_the_check_asks_the_one_reader_of_the_limits(monkeypatch):
    monkeypatch.setattr(assembly_settings, "layer_limits", lambda flat, nozzle: (0.5, 0.6))
    machine = preset("printer", {"min_layer_height": ["0.08"], "max_layer_height": ["0.28"]})
    with pytest.raises(LayerHeightOutOfRange):
        compose_project_settings(
            preset("process", {}),
            preset("filament", {}),
            machine,
            nozzle=1,
            nozzle_count=1,
            overrides={"layer_height": 0.2},
        )


@pytest.mark.parametrize(
    "values",
    [
        {"layer_height": float("nan")},
        {"nozzle_temperature": 250},
        {"sparse_infill_density": 120},
        {"support_type": "tree(manual)"},
    ],
)
def test_invalid_or_machine_coupled_choices_rejected(values):
    with pytest.raises(ValidationError):
        AssemblyProcessOverrides(**values)


def test_brim_reserves_edges_and_obstacles():
    from shapely.geometry import Point, Polygon

    zone = reserve_brim(Zone(100, 100, excluded=[[(40, 40), (50, 40), (50, 50), (40, 50)]]), 5)
    assert not any(Polygon(p).contains(Point(2, 2)) for p in zone.allowed)
    assert any(Polygon(p).contains(Point(20, 20)) for p in zone.allowed)
    assert any(Polygon(p).contains(Point(38, 45)) for p in zone.excluded)


@pytest.mark.parametrize(
    ("key", "value"),
    [("sparse_infill_pattern", "tpmsd"), ("seam_position", "aligned_back"), ("brim_type", "brim_ears")],
)
def test_studio_refuses_values_it_cannot_slice(key, value):
    overrides = AssemblyProcessOverrides(**{key: value}).model_dump(exclude_none=True)
    process, filament, machine = (preset(slot, {}) for slot in ("process", "filament", "printer"))
    with pytest.raises(ProcessValueUnsupported) as error:
        compose_project_settings(
            process, filament, machine, nozzle=1, nozzle_count=1, overrides=overrides, slicer="bambu_studio"
        )
    assert (error.value.field, error.value.value) == (key, value)
    orca = compose_project_settings(
        process, filament, machine, nozzle=1, nozzle_count=1, overrides=overrides, slicer="orcaslicer"
    )
    assert json.loads(orca)[key] == value


@pytest.mark.parametrize(
    ("pattern", "token"), [("lockedzag", "lockedzag"), ("crosshatch", "crosshatch"), ("rectilinear", "zig-zag")]
)
def test_studio_uses_its_native_infill_tokens(pattern, token):
    process, filament, machine = (preset(slot, {}) for slot in ("process", "filament", "printer"))
    result = compose_project_settings(
        process,
        filament,
        machine,
        nozzle=1,
        nozzle_count=1,
        overrides={"sparse_infill_pattern": pattern},
        slicer="bambu_studio",
    )
    assert json.loads(result)["sparse_infill_pattern"] == token


@pytest.mark.parametrize(
    ("asked", "profile", "slicer", "written"),
    [
        ({"sparse_infill_density": 100}, "gyroid", "bambu_studio", "zig-zag"),
        ({"sparse_infill_density": 100, "sparse_infill_pattern": "grid"}, "concentric", "bambu_studio", "zig-zag"),
        ({"sparse_infill_density": 100}, "concentric", "bambu_studio", "concentric"),
        ({"sparse_infill_density": 99}, "gyroid", "bambu_studio", "gyroid"),
        ({"wall_loops": 4}, "gyroid", "bambu_studio", "gyroid"),  # the profile's own 100 % stays its own
        ({"sparse_infill_density": 100}, "gyroid", "orcaslicer", "gyroid"),
    ],
)
def test_full_infill_has_a_pattern_studio_slices_it_with(asked, profile, slicer, written):
    """Studio refuses 100 % with a sparse pattern, and its own tab turns such a one into Rectilinear."""
    process = preset("process", {"sparse_infill_pattern": profile, "sparse_infill_density": "100%"})
    result = json.loads(
        compose_project_settings(
            process,
            preset("filament", {}),
            preset("printer", {}),
            nozzle=1,
            nozzle_count=1,
            overrides=asked,
            slicer=slicer,
        )
    )
    assert result["sparse_infill_pattern"] == written
    changed = result["different_settings_to_system"][0].split(";")
    assert ("sparse_infill_pattern" in changed) == (written != profile or "sparse_infill_pattern" in asked)


def test_auto_and_preset_brim_do_not_narrow_the_work_zone():
    zone = Zone(100, 100)
    auto = {"brim_type": "auto_brim", "brim_width": 24}
    assert reserve_overridden_brim(zone, auto, {"brim_type": "auto_brim"}) is zone
    assert reserve_overridden_brim(zone, {"brim_type": "outer_only", "brim_width": 6}, {}) is zone
