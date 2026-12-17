"""Mix edits with Studio's limits, the broken-mix check, recolouring and the sublayer value (G01·Н §9–§11).

An edit is for one slice: it goes into a copy of the 3MF, never into the
input bytes. Every row of §10's table refuses with 422
``mixed_filament_edit_invalid``, naming the mix by its slot in the file and the
field that is out of bounds.
"""

from __future__ import annotations

import json
import zipfile
from io import BytesIO

import pytest
from fastapi import HTTPException

from backend.app.schemas.slicer import MixEdit
from backend.app.services.mix_colour import mix_colour
from backend.app.services.mix_edits import (
    BrokenMix,
    apply_mix_edits,
    broken_mixes,
    effective_sublayer,
    parse_gradient_curve,
    recolour_mixes,
)
from backend.app.utils.mixed_filaments import Mix, project_mixes
from backend.tests._fixtures.mixed_3mf import MixSpec, build, project_settings


def _source(**extra) -> bytes:
    """Two physical slots, mix 3 of both (20/80), gradient mix 4 of both, three-part mix 5 of 1, 2, 1."""
    project = project_settings(
        slots=5,
        mixes=[
            MixSpec(slot=3, components="1,2", ratios="0.2000,0.8000"),
            MixSpec(slot=4, components="1,2", ratios="0.5000,0.5000", gradient=True, gradient_range="0.9000,0.1000"),
            MixSpec(slot=5, components="1,2,1", ratios="0.3000,0.4000,0.3000"),
        ],
        colours=["#0086D6", "#EC008C", "#965E9E", "#6F517D", "#7F7F7F"],
        extra=extra,
    )
    return build(project=project, objects={1: 3})


def _project(data: bytes) -> dict:
    with zipfile.ZipFile(BytesIO(data)) as zf:
        return json.loads(zf.read("Metadata/project_settings.config"))


def _refusal(data: bytes, edit: MixEdit) -> dict:
    with pytest.raises(HTTPException) as caught:
        apply_mix_edits(data, [edit])
    assert caught.value.status_code == 422
    detail = caught.value.detail
    assert detail["error"] == "mixed_filament_edit_invalid"
    assert "—" not in detail["message"]
    return detail


# --- §10's table, row by row ------------------------------------------------------------


@pytest.mark.parametrize(
    "ratios",
    [
        pytest.param([9, 91], id="a share of 9"),
        pytest.param([20, 79], id="sum 99"),
        pytest.param([20, 40, 40], id="three shares for two components"),
    ],
)
def test_ratios_out_of_bounds_refuse(ratios):
    detail = _refusal(_source(), MixEdit(slot=3, ratios=ratios))
    assert (detail["slot"], detail["field"]) == (3, "ratios")


def test_gradient_on_three_components_refuses():
    detail = _refusal(_source(), MixEdit(slot=5, gradient=(0.2, 0.8)))
    assert (detail["slot"], detail["field"]) == (5, "gradient")


@pytest.mark.parametrize("ends", [(0.05, 0.9), (0.1, 0.95)])
def test_gradient_ends_out_of_bounds_refuse(ends):
    detail = _refusal(_source(), MixEdit(slot=4, gradient=ends))
    assert (detail["slot"], detail["field"]) == (4, "gradient")


@pytest.mark.parametrize(
    "curve",
    [
        pytest.param("0,0.2|1,0.95", id="y of 0.95"),
        pytest.param("0.5,0.5", id="one point"),
        pytest.param("0,0.2,1|1,0.8", id="a segment of three fields"),
    ],
)
def test_curve_out_of_bounds_refuses(curve):
    detail = _refusal(_source(), MixEdit(slot=4, curve=curve))
    assert (detail["slot"], detail["field"]) == (4, "curve")


def test_per_part_without_gradient_refuses():
    detail = _refusal(_source(), MixEdit(slot=3, per_part=True))
    assert (detail["slot"], detail["field"]) == (3, "per_part")


def test_an_edit_of_a_slot_that_is_no_mix_refuses():
    detail = _refusal(_source(), MixEdit(slot=1, ratios=[50, 50]))
    assert (detail["slot"], detail["field"]) == (1, "slot")


# --- the bounds that pass ---------------------------------------------------------------


def test_bounds_that_pass_are_written_as_studio_writes_them():
    source = _source()
    out, changed = apply_mix_edits(
        source,
        [
            MixEdit(slot=3, ratios=[10, 90]),
            MixEdit(slot=4, gradient=(0.1, 0.9), curve="0,0.1|0.5,0.5,,0.2|1,0.9", per_part=True),
        ],
    )
    assert changed == frozenset({3, 4})
    project = _project(out)
    assert project["filament_mixed_sublayer_ratios"][2] == "0.1000,0.9000"
    assert project["filament_mixed_gradient"][3] == "1"
    assert project["filament_mixed_gradient_range"][3] == "0.1000,0.9000"
    assert project["filament_mixed_gradient_curve"][3] == "0.0000,0.1000|0.5000,0.5000,,0.2000|1.0000,0.9000"
    assert project["filament_mixed_gradient_per_part"][3] == "1"
    # The copy changed; the bytes it was made from did not.
    assert _project(source)["filament_mixed_sublayer_ratios"][2] == "0.2000,0.8000"
    mixes = {mix.slot: mix for mix in project_mixes(zipfile.ZipFile(BytesIO(out)))}
    assert mixes[3].ratios == (0.1, 0.9) and mixes[4].gradient == (0.1, 0.9)


def test_no_edits_return_the_same_bytes():
    source = _source()
    assert apply_mix_edits(source, []) == (source, frozenset())


def test_parse_gradient_curve_follows_studios_rules():
    assert parse_gradient_curve("1,0.9|0,0.1") == [(0.0, 0.1, None, None), (1.0, 0.9, None, None)]
    assert parse_gradient_curve("-0.5,0.2||1.5,0.8,nan,") == [(0.0, 0.2, None, None), (1.0, 0.8, None, None)]
    assert parse_gradient_curve("0,0.2,0.5,0.25|1,0.8") == [(0.0, 0.2, 0.5, 0.25), (1.0, 0.8, None, None)]
    assert parse_gradient_curve("0,0.05|1,0.8") is None
    assert parse_gradient_curve("0,0.2") is None
    assert parse_gradient_curve("a,0.2|1,0.8") is None


# --- the broken mix ---------------------------------------------------------------------


def _mix(slot: int, components: tuple[int, ...]) -> Mix:
    return Mix(
        slot=slot,
        type="PLA",
        colour="#000000",
        components=components,
        ratios=(),
        gradient=None,
        curve="",
        per_part=False,
        colour_type="",
    )


def test_broken_mixes_name_each_reason():
    mixes = [_mix(3, (1, 2)), _mix(4, (1, 9)), _mix(5, (1, 3)), _mix(6, (1,))]
    types = {1: "PLA", 2: "PLA"}
    assert broken_mixes(mixes, 2, types, None) == [
        BrokenMix(4, "component_missing"),
        BrokenMix(5, "component_not_physical"),
        BrokenMix(6, "component_missing"),
    ]
    assert broken_mixes([_mix(3, (1, 2))], 2, {1: "PLA", 2: "PETG"}, None) == [BrokenMix(3, "types_differ")]
    assert broken_mixes([_mix(3, (1, 2))], 2, types, {1: 0.4, 2: 0.6}) == [BrokenMix(3, "diameters_differ")]
    assert broken_mixes([_mix(3, (1, 2))], 2, types, {1: 0.4, 2: 0.40}) == []
    # A physical slot after a mix (it slices as designed) is a physical component, not a missing one.
    assert broken_mixes([_mix(2, (1, 3))], 2, {1: "PLA", 3: "PLA"}, None) == []


# --- recolouring --------------------------------------------------------------------------


def test_an_edited_mix_takes_its_new_colour():
    edited, changed = apply_mix_edits(_source(), [MixEdit(slot=3, ratios=[50, 50])])
    out = recolour_mixes(edited, {1: "#0090DA", 2: "#E24585"}, edited=changed, broken=frozenset())
    assert _project(out)["filament_colour"][2] == mix_colour(["#0090DA", "#E24585"], [0.5, 0.5])


def test_an_unchanged_mix_with_the_files_colours_keeps_studios_colour():
    source = _source()
    out = recolour_mixes(source, {1: "#0086D6", 2: "#EC008C"}, edited=frozenset(), broken=frozenset())
    assert _project(out)["filament_colour"][2:5] == ["#965E9E", "#6F517D", "#7F7F7F"]


def test_the_same_colour_in_another_spelling_is_no_change():
    source = _source()
    out = recolour_mixes(source, {1: "#0086d6ff", 2: "#ec008c"}, edited=frozenset(), broken=frozenset())
    assert _project(out)["filament_colour"][2] == "#965E9E"


def test_a_component_in_another_colour_recolours_the_mix():
    out = recolour_mixes(
        _source(filament_multi_colour=["", "", "#965E9E", "#6F517D", ""]),
        {1: "#0090DA", 2: "#E24585"},
        edited=frozenset(),
        broken=frozenset(),
    )
    project = _project(out)
    assert project["filament_colour"][2] == mix_colour(["#0090DA", "#E24585"], [0.2, 0.8])
    assert project["filament_multi_colour"][2] == project["filament_colour"][2]
    # The gradient is the even split of its ends.
    assert project["filament_colour"][3] == mix_colour(["#0090DA", "#E24585"], [0.5, 0.5])


def test_a_broken_mix_keeps_its_colour():
    out = recolour_mixes(_source(), {1: "#0090DA", 2: "#E24585"}, edited=frozenset({3}), broken=frozenset({3}))
    assert _project(out)["filament_colour"][2] == "#965E9E"


# --- the effective sublayer value ---------------------------------------------------------


def test_effective_sublayer_with_profiles():
    # M4: what the panel typed wins.
    assert effective_sublayer(typed="1", designer="0", chain="0", chain_resolved=True, project="0", as_designed=False)
    # The designer's key, taken, comes next.
    assert effective_sublayer(typed=None, designer="1", chain="0", chain_resolved=True, project="0", as_designed=False)
    # M4b: the profile chain, else the slicer's default (off) – never the project's unmarked value.
    assert effective_sublayer(typed=None, designer=None, chain="1", chain_resolved=True, project="0", as_designed=False)
    assert (
        effective_sublayer(typed=None, designer=None, chain=None, chain_resolved=True, project="1", as_designed=False)
        is False
    )
    # A chain nobody could resolve is unknown, never a guessed "off".
    assert (
        effective_sublayer(typed=None, designer=None, chain=None, chain_resolved=False, project="1", as_designed=False)
        is None
    )


def test_effective_sublayer_as_designed():
    # M4c: the project's value, else the default.
    assert effective_sublayer(
        typed=None, designer=None, chain=None, chain_resolved=False, project="1", as_designed=True
    )
    assert (
        effective_sublayer(typed="1", designer=None, chain="1", chain_resolved=True, project=None, as_designed=True)
        is False
    )
