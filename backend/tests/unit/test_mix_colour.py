"""A mix's colour is Bambu Studio's (G01·Н spec §11): measured recipes first, then the mixing model.

The vectors are the colours Studio's own code gives (upstream's ``filamentMixer.test.ts``,
checked against ``blend_color_multi``): an exact measured recipe, a 2-colour Lab
interpolation past the hull (14/86), a 3-colour IDW, and the polynomial model where
no recipe of the components exists.
"""

from __future__ import annotations

import pytest

from backend.app.services.mix_colour import colour_of, mix_colour, same_colour
from backend.app.utils.mixed_filaments import Mix


@pytest.mark.parametrize(
    ("colours", "weights", "expected"),
    [
        (["#0086D6", "#EC008C"], [0.2, 0.8], "#965E9E"),
        (["#0086D6", "#EC008C"], [0.14, 0.86], "#985D9D"),
        (["#0086D6", "#EC008C", "#F4EE2A"], [0.25, 0.25, 0.5], "#86865C"),
        (["#0090DA", "#E24585"], [0.5, 0.5], "#6F517D"),
        (["#E24585", "#FCE300"], [0.5, 0.5], "#D26251"),
        (["#FCE300", "#0090DA"], [0.5, 0.5], "#519E57"),
        (["#FFFFFF", "#000000"], [0.1, 0.9], "#373737"),
        (["#0090DA", "#E24585"], [0.4, 0.6], "#7B4D77"),
        (["#FF8000", "#00A0FF"], [0.3, 0.7], "#38A873"),
        (["#0090DA", "#E24585", "#FCE300"], [0.3333, 0.3333, 0.3334], "#7E5E5E"),
        (["#0090DA", "#E24585", "#FCE300"], [0.5, 0.5, 0], "#7F5562"),
    ],
)
def test_mix_colour_is_studios(colours, weights, expected):
    assert mix_colour(colours, weights) == expected


def test_component_order_does_not_change_a_measured_colour():
    assert mix_colour(["#EC008C", "#0086D6"], [0.8, 0.2]) == "#965E9E"


def test_one_component_and_none():
    assert mix_colour(["#12abef"], [1.0]) == "#12ABEF"
    assert mix_colour([], []) == "#000000"


def test_same_colour_normalises_rgba():
    assert same_colour("#ff0000", "#FF0000FF")
    assert same_colour("FF0000", "#ff0000")
    assert not same_colour("#FF0000", "#FF000080")
    assert not same_colour("#FF0000", "#FE0000")


def _mix(components, ratios=(), gradient=None):
    return Mix(
        slot=3,
        type="PLA",
        colour="#000000",
        components=tuple(components),
        ratios=tuple(ratios),
        gradient=gradient,
        curve="",
        per_part=False,
        colour_type="",
    )


def test_colour_of_a_mix_follows_its_ratios():
    slots = {1: "#0086D6", 2: "#EC008C"}
    assert colour_of(_mix((1, 2), (0.2, 0.8)), slots) == "#965E9E"
    # Ratios that do not add up to 1 are shares: 1 and 4 are 20 % and 80 %.
    assert colour_of(_mix((1, 2), (1, 4)), slots) == "#965E9E"


def test_colour_of_a_mix_without_ratios_is_an_even_split():
    slots = {1: "#0090DA", 2: "#E24585"}
    assert colour_of(_mix((1, 2)), slots) == mix_colour(["#0090DA", "#E24585"], [0.5, 0.5])


def test_colour_of_a_gradient_is_the_even_split_of_its_ends():
    slots = {1: "#0090DA", 2: "#E24585"}
    assert colour_of(_mix((1, 2), (0.9, 0.1), gradient=(0.1, 0.9)), slots) == "#6F517D"
