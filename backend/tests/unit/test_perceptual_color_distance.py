"""The server's CIEDE2000 is the frontend's (`utils/amsHelpers.colorDistance`), figure for figure.

The routing ranks trays by it (C28) and the print dialog's provisional mapping by the frontend
copy; ``nearestColourMatch.test.ts`` holds the same figures.
"""

import pytest

from backend.app.utils.color_utils import perceptual_color_distance


def test_the_same_figures_as_the_frontend():
    assert perceptual_color_distance("1E4821", "007040") == pytest.approx(13.421021813237324, abs=1e-6)
    assert perceptual_color_distance("1E4821", "301020") == pytest.approx(44.193208251361014, abs=1e-6)


def test_identical_symmetric_and_alpha_blind():
    assert perceptual_color_distance("1E4821", "1E4821") == pytest.approx(0, abs=1e-9)
    assert perceptual_color_distance("#1E4821", "1E4821") == pytest.approx(0, abs=1e-9)
    assert perceptual_color_distance("1E4821FF", "1E482100") == pytest.approx(0, abs=1e-9)
    assert perceptual_color_distance("1E4821", "38202F") == pytest.approx(
        perceptual_color_distance("38202F", "1E4821"), abs=1e-12
    )


@pytest.mark.parametrize("bad", [None, "", "12345", "GGGGGG"])
def test_an_unusable_colour_has_no_distance(bad):
    assert perceptual_color_distance(bad, "1E4821") is None
    assert perceptual_color_distance("1E4821", bad) is None
