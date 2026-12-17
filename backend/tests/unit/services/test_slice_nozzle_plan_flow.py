"""One reader of a slice's printer profile, its printers' nozzles and the flow per extruder
(G01·П1 §3, §5, §6, C01).

Profiles are the resolved values Bambu Studio 02.09.02.6x gives (its machine catalogue and
the sidecar's measured output); printers are built by hand. Inside the planner a side is
the slicer extruder (1, 2); a printer's nozzles are keyed by the MQTT extruder and reached
through ``physical_extruder_map``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.services.bambu_mqtt import NozzleInfo
from backend.app.services.slice_nozzle_plan import (
    FLOW_NAMES,
    ORCA_FLOW_NAMES,
    Hotend,
    PrinterNozzles,
    flow_name,
    plan_flow,
    printer_fits,
    profile_extruders,
    read_printer_nozzles,
    same_size,
)
from backend.app.utils.direct_rack import RackHotend

DD = "Direct Drive"
H2D_VALUES = {
    "printer_model": "Bambu Lab H2D",
    "nozzle_diameter": ["0.4", "0.4"],
    "physical_extruder_map": ["1", "0"],
    "extruder_type": [DD, DD],
    "extruder_variant_list": [
        "Direct Drive Standard,Direct Drive High Flow,Direct Drive E3D High Flow",
        "Direct Drive Standard,Direct Drive High Flow,Direct Drive TPU High Flow,Direct Drive E3D High Flow",
    ],
    "default_nozzle_volume_type": ["Standard", "Standard"],
    "extruder_max_nozzle_count": ["1", "1"],
}
X2D_VALUES = {
    **H2D_VALUES,
    "printer_model": "Bambu Lab X2D",
    "extruder_type": [DD, "Bowden"],
    "extruder_variant_list": [
        "Direct Drive Standard,Direct Drive High Flow,Direct Drive E3D High Flow",
        "Bowden Standard,Bowden High Flow,Bowden E3D High Flow",
    ],
}
H3C_VALUES = {
    "printer_model": "Bambu Lab H3C",
    "nozzle_diameter": ["0.4"],
    "physical_extruder_map": ["0"],
    "extruder_type": [DD],
    "extruder_variant_list": ["Direct Drive Standard,Direct Drive High Flow,Direct Drive TPU285"],
    "extruder_max_nozzle_count": ["9"],
    "default_nozzle_volume_type": ["Standard"] * 7 + ["TPU285", "Standard"],
}
H2C_VALUES = {
    "printer_model": "Bambu Lab H2C",
    "nozzle_diameter": ["0.4", "0.4"],
    "physical_extruder_map": ["1", "0"],
    "extruder_type": [DD, DD],
    "extruder_variant_list": [
        "Direct Drive Standard,Direct Drive High Flow,Direct Drive E3D High Flow",
        "Direct Drive Standard,Direct Drive High Flow",
    ],
    "extruder_max_nozzle_count": ["1", "6"],
    "default_nozzle_volume_type": ["Standard", "Standard"],
}
X1C_VALUES = {
    "printer_model": "Bambu Lab X1 Carbon",
    "nozzle_diameter": ["0.4"],
    "physical_extruder_map": ["0"],
    "extruder_type": [DD],
    "extruder_variant_list": ["Direct Drive Standard,Direct Drive High Flow"],
    "default_nozzle_volume_type": ["Standard"],
}

H2D = profile_extruders(H2D_VALUES)
H2D_DEFAULT_HF_RIGHT = profile_extruders({**H2D_VALUES, "default_nozzle_volume_type": ["Standard", "High Flow"]})
H3C = profile_extruders(H3C_VALUES)
H2C = profile_extruders(H2C_VALUES)
BS = {"slicer": "bambu_studio", "project_flow": None}


def heads(printer_id=1, *, left=(0.4, "standard"), right=(0.4, "standard")):
    """An H2D-like printer: MQTT 1 is the left hotend, MQTT 0 the right."""
    return PrinterNozzles(printer_id, {1: Hotend(*left), 0: Hotend(*right)}, (), ())


def rack(printer_id, *hotends, left=(0.4, "standard")):
    return PrinterNozzles(printer_id, {1: Hotend(*left)}, tuple(Hotend(*h) for h in hotends), ())


p1_left_unread_right_hf = heads(1, left=(0.4, None), right=(0.4, "high_flow"))
p2_standard_both = heads(2)


# --- names -----------------------------------------------------------------------------


def test_flow_names_are_bambu_studios_and_orca_lacks_tpu285():
    assert FLOW_NAMES == ("Standard", "High Flow", "TPU High Flow", "TPU285", "E3D High Flow")
    assert ORCA_FLOW_NAMES == ("Standard", "High Flow", "TPU High Flow", "E3D High Flow")
    assert flow_name("high_flow") == "High Flow" and flow_name("tpu285") == "TPU285"
    assert flow_name("") is None and flow_name(None) is None and flow_name("hybrid") is None


def test_diameter_spellings_are_one_size():
    assert same_size("0.40", 0.4) and same_size("0.4", "0.40") and not same_size("n/a", 0.4)
    assert not same_size(None, 0.4) and not same_size(0.6, 0.4)


# --- the profile (§5) ------------------------------------------------------------------


def test_profile_missing_keys_decides_nothing():
    assert profile_extruders({"nozzle_diameter": ["0.4", "0.4"]}) is None
    assert profile_extruders(None) is None and profile_extruders({}) is None
    assert profile_extruders({**H2D_VALUES, "physical_extruder_map": ["0"]}) is None


def test_a_single_extruder_profile_needs_no_map():
    profile = profile_extruders({k: v for k, v in X1C_VALUES.items() if k != "physical_extruder_map"})
    assert profile.count == 1 and profile.physical_map == (0,)


def test_h2d_reads_each_extruders_variants_and_diameter():
    assert H2D.count == 2 and H2D.physical_map == (1, 0) and H2D.diameters == (0.4, 0.4)
    assert H2D.variants[0] == frozenset({"Standard", "High Flow", "E3D High Flow"})
    assert H2D.variants[1] == frozenset({"Standard", "High Flow", "TPU High Flow", "E3D High Flow"})
    assert H2D.rack_extruder is None and not H2D.direct_rack and H2D.model == "H2D"


def test_x2d_bowden_extruder_looks_for_bowden_high_flow():
    x2d = profile_extruders(X2D_VALUES)
    assert x2d.variants[1] == frozenset({"Standard", "High Flow", "E3D High Flow"})
    wrong_prefix = profile_extruders(
        {**X2D_VALUES, "extruder_variant_list": [X2D_VALUES["extruder_variant_list"][0], "Direct Drive High Flow"]}
    )
    assert wrong_prefix.variants[1] == frozenset()


def test_without_a_variant_list_the_printer_variants_are_read():
    values = {k: v for k, v in X2D_VALUES.items() if k != "extruder_variant_list"}
    values["printer_extruder_variant"] = ["Direct Drive Standard", "Direct Drive High Flow", "Bowden Standard"]
    profile = profile_extruders(values)
    assert profile.variants == (frozenset({"Standard", "High Flow"}), frozenset({"Standard"}))


def test_racks_are_read_from_the_max_nozzle_count():
    assert H2C.rack_extruder == 2 and not H2C.direct_rack
    assert H3C.rack_extruder == 1 and H3C.direct_rack


def test_the_model_is_the_first_field_naming_a_known_model():
    assert profile_extruders(X1C_VALUES).model == "X1C"
    no_model = {k: v for k, v in X2D_VALUES.items() if k != "printer_model"}
    assert profile_extruders({**no_model, "printer_settings_id": "# Bambu Lab X2D 0.4 nozzle"}).model == "X2D"
    assert profile_extruders({**no_model, "name": "My farm X2D", "inherits": "Bambu Lab X2D 0.4 nozzle"}).model == "X2D"
    assert profile_extruders({**no_model, "name": "Something"}).model is None


def test_one_value_default_is_every_extruders():
    assert profile_extruders({**H2D_VALUES, "default_nozzle_volume_type": ["High Flow"]}).defaults == (
        "High Flow",
        "High Flow",
    )


def test_defaults_per_extruder_and_per_position():
    assert H2D_DEFAULT_HF_RIGHT.defaults == ("Standard", "High Flow")
    # One value per position of the H2C's slots (1 + 6): the rack's six all High Flow.
    h2c = profile_extruders({**H2C_VALUES, "default_nozzle_volume_type": ["Standard"] + ["High Flow"] * 6})
    assert h2c.defaults == ("Standard", "High Flow")
    # Another count (neither 1, nor the extruders, nor the positions): Standard.
    assert profile_extruders({**H2D_VALUES, "default_nozzle_volume_type": ["High Flow"] * 3}).defaults == (
        "Standard",
        "Standard",
    )


def test_mixed_rack_default_is_standard():
    assert H3C.defaults == ("Standard",)  # [Standard x7, TPU285, Standard] -> Hybrid -> Standard


def test_a_default_without_a_variant_or_a_name_is_standard():
    # TPU High Flow on the left: no variant there.
    assert profile_extruders({**H2D_VALUES, "default_nozzle_volume_type": ["TPU High Flow"]}).defaults == (
        "Standard",
        "TPU High Flow",
    )
    assert profile_extruders({**H2D_VALUES, "default_nozzle_volume_type": ["Extra High Flow"]}).defaults == (
        "Standard",
        "Standard",
    )


# --- the printers' nozzles (§3) -----------------------------------------------------


def _snapshot(model, diameters=None, *, rack_hotends=(), direct=False):
    return SimpleNamespace(
        model=model,
        nozzle_diameters=dict(diameters or {}),
        rack=SimpleNamespace(hotends=tuple(rack_hotends)),
        layout=SimpleNamespace(direct_rack=direct),
        sources=(),
    )


class Manager:
    def __init__(self, state=None, snapshot=None):
        self.state, self.snapshot = state, snapshot

    def peek_status(self, printer_id):
        return self.state, 0.0, False

    def get_feed_snapshot(self, printer_id):
        return self.snapshot

    def get_status(self, printer_id):
        raise AssertionError("the plan never asks get_status")

    def is_connected(self, printer_id):
        raise AssertionError("the plan never asks is_connected")


def test_heads_are_read_by_mqtt_extruder():
    state = SimpleNamespace(nozzles=[NozzleInfo(nozzle_flow="high_flow"), NozzleInfo()], nozzle_rack=[])
    nozzles = read_printer_nozzles(Manager(state, _snapshot("H2D", {0: (0.4,), 1: (0.4,)})), 5)
    assert nozzles.printer_id == 5
    assert nozzles.heads[0] == Hotend(0.4, "high_flow") and nozzles.heads[1] == Hotend(0.4, None)
    assert nozzles.rack == ()


def test_a_head_of_two_sizes_has_no_diameter():
    state = SimpleNamespace(nozzles=[NozzleInfo(nozzle_flow="standard")], nozzle_rack=[])
    assert read_printer_nozzles(Manager(state, _snapshot("X1C", {0: (0.4, 0.6)})), 1).heads[0].diameter is None


def test_no_client_reads_nothing():
    assert read_printer_nozzles(Manager(None, None), 1) is None


def test_an_h2c_rack_is_its_docks_and_a_mounted_carriage():
    entries = [
        {"id": 0, "type": "HS00", "diameter": "0.4", "serial_number": "N/A", "max_temp": 0},  # stands empty
        {"id": 1, "type": "HS00", "diameter": "0.4", "serial_number": "N/A", "max_temp": 0},  # the left hotend
        {"id": 16, "type": "HH00", "diameter": "0.4", "serial_number": "A1", "max_temp": 320},
        {"id": 17, "type": "HS01", "diameter": "0.6", "serial_number": "A2", "max_temp": 320},
    ]
    state = SimpleNamespace(nozzles=[NozzleInfo(), NozzleInfo(nozzle_flow="standard")], nozzle_rack=entries)
    nozzles = read_printer_nozzles(Manager(state, _snapshot("H2C", {1: (0.4,)})), 1)
    assert nozzles.rack == (Hotend(0.4, "high_flow"), Hotend(0.6, "standard"))
    mounted = [{**entries[0], "type": "HH00", "serial_number": "C9", "max_temp": 320}, *entries[1:]]
    state.nozzle_rack = mounted
    assert Hotend(0.4, "high_flow") in read_printer_nozzles(Manager(state, _snapshot("H2C")), 1).rack
    assert len(read_printer_nozzles(Manager(state, _snapshot("H2C")), 1).rack) == 3


def test_a_direct_rack_is_its_existing_hotends():
    hotends = [
        RackHotend(addr=0, exists=True, diameter=0.4, flow="high_flow"),
        RackHotend(addr=1, exists=False),
        RackHotend(addr=2, exists=True, is_hotend=False, diameter=0.4, flow="standard"),
        RackHotend(addr=3, exists=True, diameter=0.4, flow=""),
    ]
    state = SimpleNamespace(nozzles=[NozzleInfo()], nozzle_rack=[])
    nozzles = read_printer_nozzles(Manager(state, _snapshot("H3C", rack_hotends=hotends, direct=True)), 1)
    assert nozzles.rack == (Hotend(0.4, "high_flow"), Hotend(0.4, None))


# --- fit (§6) ---------------------------------------------------------------------------


def test_a_printer_fits_on_the_extruders_asked_only():
    assert printer_fits(H2D, p1_left_unread_right_hf, [2]) == {2: "High Flow"}
    assert printer_fits(H2D, p1_left_unread_right_hf, [1, 2]) is None
    assert printer_fits(H2D, heads(left=(0.6, "standard")), [1]) is None
    assert printer_fits(H2D, heads(left=(None, "standard")), [1]) is None


def test_a_rack_fits_when_every_hotend_of_the_size_shares_a_class():
    assert printer_fits(H2C, rack(1, (0.4, "high_flow"), (0.4, "high_flow"), (0.6, "standard")), [2]) == {
        2: "High Flow"
    }
    assert printer_fits(H2C, rack(1, (0.4, "high_flow"), (0.4, "standard")), [2]) is None
    assert printer_fits(H2C, rack(1, (0.4, "high_flow"), (0.4, None)), [2]) is None
    assert printer_fits(H2C, rack(1, (0.6, "high_flow")), [2]) is None


# --- the flow (§6) ------------------------------------------------------------------------


def test_not_given_takes_first_fitting_printer():
    d = plan_flow(H2D, None, [p1_left_unread_right_hf, p2_standard_both], frozenset({1, 2}), **BS)
    assert d.names == ("Standard", "Standard") and not d.explicit


def test_not_given_and_no_printer_fits_sends_nothing():
    d = plan_flow(H2D, None, [p1_left_unread_right_hf], frozenset({1, 2}), **BS)
    assert d.names is None and not d.explicit and d.log


def test_null_fill_reads_only_unnamed_used_extruders():
    d = plan_flow(H2D, ["High Flow", None], [p1_left_unread_right_hf, p2_standard_both], frozenset({1, 2}), **BS)
    assert d.names == ("High Flow", "High Flow") and d.explicit


def test_null_with_no_fitting_printer_takes_profile_default():
    d = plan_flow(H2D_DEFAULT_HF_RIGHT, ["Standard", None], [], frozenset({1, 2}), **BS)
    assert d.names == ("Standard", "High Flow")


def test_null_takes_the_projects_own_flow_first():
    d = plan_flow(
        H2D, ["High Flow", None], [], frozenset({1, 2}), slicer="bambu_studio", project_flow=("High Flow", "High Flow")
    )
    assert d.names == ("High Flow", "High Flow")


def test_a_project_flow_shorter_than_the_extruders_is_not_read():
    d = plan_flow(
        H2D_DEFAULT_HF_RIGHT, ["Standard", None], [], frozenset({1, 2}), **{**BS, "project_flow": ("TPU High Flow",)}
    )
    assert d.names == ("Standard", "High Flow")


def test_unusable_project_entry_is_standard_not_profile_default():
    d = plan_flow(
        H2D_DEFAULT_HF_RIGHT,
        ["Standard", None],
        [],
        frozenset({1, 2}),
        slicer="bambu_studio",
        project_flow=("Standard", "Hybrid"),
    )
    assert d.names == ("Standard", "Standard")


def test_all_null_is_not_sent():
    kw = {"slicer": "bambu_studio", "project_flow": None}
    assert plan_flow(H2D, [None, None], [], frozenset({1, 2}), **kw) == plan_flow(
        H2D, None, [], frozenset({1, 2}), **kw
    )
    assert plan_flow(H2D, [None], [], frozenset({1, 2}), **kw) == plan_flow(H2D, None, [], frozenset({1, 2}), **kw)


def test_explicit_class_the_profile_lacks_is_422():
    for requested in (["TPU High Flow", None], ["TPU285", None], [None, "Hybrid"]):
        with pytest.raises(HTTPException) as raised:
            plan_flow(H2D, requested, [], frozenset({1, 2}), **BS)
        assert raised.value.status_code == 422


def test_explicit_length_mismatch_is_422():
    with pytest.raises(HTTPException) as raised:
        plan_flow(H2D, ["High Flow"], [], frozenset({1, 2}), **BS)
    assert raised.value.status_code == 422


def test_unresolved_profile_sends_names_as_given_null_as_standard():
    assert plan_flow(None, ["High Flow", None], [], frozenset(), **BS).names == ("High Flow", "Standard")
    assert plan_flow(None, None, [p2_standard_both], frozenset(), **BS).names is None


def test_orca_refuses_tpu285_without_profile():
    with pytest.raises(HTTPException) as raised:
        plan_flow(None, ["TPU285"], [], frozenset(), slicer="orcaslicer", project_flow=None)
    assert raised.value.status_code == 422
    assert plan_flow(None, ["TPU285"], [], frozenset(), **BS).names == ("TPU285",)


def test_h3c_mixed_rack_does_not_fit_next_printer_does():
    h3c_eight_std_one_hf = rack(1, *[(0.4, "standard")] * 8, (0.4, "high_flow"))
    h3c_nine_hf = rack(2, *[(0.4, "high_flow")] * 9)
    assert plan_flow(H3C, None, [h3c_eight_std_one_hf, h3c_nine_hf], frozenset({1}), **BS).names == ("High Flow",)


def test_h3c_unread_class_hotend_does_not_fit():
    h3c = rack(1, (0.4, "high_flow"), (0.4, None))
    assert plan_flow(H3C, None, [h3c], frozenset({1}), **BS).names is None


def test_h2c_rack_extruder_class_from_docks():
    h2c = rack(1, (0.4, "high_flow"), (0.4, "high_flow"), (0.6, "standard"), left=(0.4, "standard"))
    assert plan_flow(H2C, None, [h2c], frozenset({1, 2}), **BS).names == ("Standard", "High Flow")


def test_unused_extruder_keeps_its_class_when_profile_has_it():
    printer = heads(left=(0.4, "standard"), right=(0.4, "high_flow"))
    assert plan_flow(H2D, None, [printer], frozenset({1}), **BS).names == ("Standard", "High Flow")
    # TPU High Flow on the unused left: the left has no such variant.
    printer = heads(left=(0.4, "tpu_high_flow"), right=(0.4, "standard"))
    assert plan_flow(H2D, None, [printer], frozenset({2}), **BS).names == ("Standard", "Standard")
    # Unread on the unused left: Standard.
    printer = heads(left=(None, None), right=(0.4, "high_flow"))
    assert plan_flow(H2D, None, [printer], frozenset({2}), **BS).names == ("Standard", "High Flow")


def test_class_without_variant_becomes_standard_with_log():
    printer = heads(left=(0.4, "tpu_high_flow"), right=(0.4, "standard"))
    d = plan_flow(H2D, None, [printer], frozenset({1, 2}), **BS)
    assert d.names == ("Standard", "Standard")
    assert any("TPU High Flow" in line for line in d.log)


def test_a_standard_says_why_it_is_standard():
    # An unread class on the unused left: the printer did not say, the profile is not to blame.
    unread = plan_flow(H2D, None, [heads(7, left=(None, None), right=(0.4, "high_flow"))], frozenset({2}), **BS)
    assert unread.sources[0] == ("unread", 7)
    # A class the profile has no variant for: the profile's lack, named with the printer.
    lacks = plan_flow(H2D, None, [heads(7, left=(0.4, "tpu_high_flow"))], frozenset({2}), **BS)
    assert lacks.sources[0] == ("standard", 7)
    # A profile default it has no variant for was already Standard: no usable variant, not the default.
    unusable = profile_extruders({**H2D_VALUES, "default_nozzle_volume_type": ["Extra High Flow"]})
    replaced = plan_flow(unusable, ["Standard", None], [], frozenset({1, 2}), **BS)
    assert replaced.names == ("Standard", "Standard") and replaced.sources[1] == ("standard", None)
    kept = plan_flow(H2D_DEFAULT_HF_RIGHT, ["Standard", None], [], frozenset({1, 2}), **BS)
    assert kept.sources[1] == ("profile", None)


def test_x1_without_class_sends_nothing():
    x1c = profile_extruders(X1C_VALUES)
    printer = PrinterNozzles(1, {0: Hotend(0.4, None)}, (), ())
    assert plan_flow(x1c, None, [printer], frozenset({1}), **BS).names is None
