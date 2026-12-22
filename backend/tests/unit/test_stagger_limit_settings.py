"""``stagger_tag_limits`` / ``stagger_location_limits`` — JSON maps id → cap, normalised on the way in."""

import json

import pytest
from pydantic import ValidationError

from backend.app.schemas.settings import AppSettings, AppSettingsUpdate


def test_the_defaults_are_empty_maps():
    s = AppSettings()
    assert s.stagger_tag_limits == "{}"
    assert s.stagger_location_limits == "{}"


def test_keys_are_sorted_numerically_and_bad_entries_dropped():
    u = AppSettingsUpdate(stagger_tag_limits='{"10": 2, "5": 1, "x": 3, "6": 0, "7": true}')
    assert json.loads(u.stagger_tag_limits) == {"5": 1, "10": 2}
    assert list(json.loads(u.stagger_tag_limits)) == ["5", "10"]


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", "3", "null"])
def test_a_non_object_is_refused(raw):
    with pytest.raises(ValidationError):
        AppSettingsUpdate(stagger_location_limits=raw)


def test_none_passes_through_as_not_provided():
    assert AppSettingsUpdate(stagger_tag_limits=None).stagger_tag_limits is None


def test_a_group_limit_goes_up_to_the_load_ceiling():
    u = AppSettingsUpdate(stagger_tag_limits='{"5": 100000}', stagger_concurrent=100000)
    assert json.loads(u.stagger_tag_limits) == {"5": 100000}
    assert u.stagger_concurrent == 100000


@pytest.mark.parametrize(
    "field,value",
    [
        ("stagger_tag_limits", '{"5": 100001}'),
        ("stagger_location_limits", '{"5": 100001}'),
        ("stagger_concurrent", 100001),
        ("stagger_concurrent", 0),
        ("stagger_default_load", 0),
        ("stagger_default_load", 100001),
        ("stagger_model_loads", "[]"),
        ("stagger_model_loads", "not json"),
        ("stagger_model_loads", '{"P1S": 0}'),
        ("stagger_model_loads", '{"P1S": 100001}'),
        ("stagger_model_loads", '{"P1S": true}'),
        ("stagger_model_loads", '{"P1S": "2"}'),
        ("stagger_model_loads", '{"": 2}'),
        ("stagger_model_loads", '{"C12": 1, "P1S": 2}'),
    ],
)
def test_a_load_or_a_limit_out_of_range_is_refused(field, value):
    with pytest.raises(ValidationError):
        AppSettingsUpdate(**{field: value})


def test_model_loads_are_stored_under_the_canonical_name():
    u = AppSettingsUpdate(stagger_model_loads='{"C12": 2, "A1 mini": 1}')
    assert json.loads(u.stagger_model_loads) == {"A1 Mini": 1, "P1S": 2}


def test_a_limit_stored_above_the_ceiling_still_reads():
    assert AppSettings(stagger_concurrent=200000).stagger_concurrent == 200000


def test_the_loads_default_to_one_for_everybody():
    s = AppSettings()
    assert (s.stagger_default_load, s.stagger_model_loads) == (1, "{}")
