"""Target-printer bounds for layout preflight must never be invented."""

import json
import zipfile
from io import BytesIO

import pytest

from backend.app.services.printer_bed import (
    BedShape,
    bed_bounds_from_3mf,
    bed_bounds_from_profile,
    bed_shape_from_profile,
    project_settings,
)


@pytest.mark.parametrize("key", ["printable_area", "bed_shape"])
def test_preserves_nonzero_bed_origin_for_both_profile_formats(key):
    value = "20x15,276x15,276x215,20x215" if key == "bed_shape" else ["20x15", "276x15", "276x215", "20x215"]
    assert bed_bounds_from_profile({key: value}) == (20, 15, 276, 215)
    assert bed_bounds_from_profile(json.dumps({key: value})) == (20, 15, 276, 215)


@pytest.mark.parametrize(
    "profile",
    [{}, {"printable_area": []}, {"printable_area": "256x256"}, {"printable_area": ["0x0", "infx1", "1x1"]}, None],
)
def test_invalid_or_missing_area_is_not_replaced_by_a_guess(profile):
    assert bed_bounds_from_profile(profile) is None


def test_embedded_bed_area_is_read_without_touching_the_source():
    source = BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "Metadata/project_settings.config", json.dumps({"printable_area": ["10x20", "210x20", "210x220", "10x220"]})
        )
    model = source.getvalue()
    assert bed_bounds_from_3mf(model) == (10, 20, 210, 220)
    assert source.getvalue() == model


def test_missing_or_invalid_embedded_settings_are_not_assumed_valid():
    assert bed_bounds_from_3mf(b"not zip") is None
    source = BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Metadata/project_settings.config", b"\x80")
    assert bed_bounds_from_3mf(source.getvalue()) is None


def test_the_shape_says_what_decides_a_plates_place():
    square = ["0x0", "350x0", "350x320", "0x320"]
    shape = bed_shape_from_profile(
        {
            "printable_area": square,
            "printable_height": "325",
            "bed_exclude_area": ["0x0", "18x0", "18x28", "0x28"],
            "extruder_printable_area": ["0x0,325x0,325x320,0x320", "25x0,350x0,350x320,25x320"],
        }
    )
    assert shape == BedShape((0, 0, 350, 320), 325, ("0x0", "18x0", "18x28", "0x28"), (175, 160))
    assert shape.size == (350, 320)
    assert shape.exclude_size == (18, 28)


def test_a_shape_without_the_rest_is_only_its_size():
    shape = bed_shape_from_profile({"printable_area": ["0x0", "256x0", "256x256", "0x256"], "printable_height": "x"})
    assert shape == BedShape((0, 0, 256, 256))
    assert shape.exclude_size == (0, 0)
    assert bed_shape_from_profile({"printable_height": "256"}) is None
    assert project_settings(b"not zip") == {}
