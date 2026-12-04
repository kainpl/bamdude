"""Pairing a new version's plates and parts with the previous ones (spec library-file-new-version r3, §2).

By object names (``name_key``) and counts only — no shape, outline or geometry (owner, r3).
"""

from __future__ import annotations

from collections import Counter

import pytest

from backend.app.services.library_version_pairing import pair_plates, part_diff, plate_sets


def plates(*plates: list[str]) -> dict:
    return {
        "plates": [
            {"index": i + 1, "printable_objects": {str(j + 1): name for j, name in enumerate(names)}}
            for i, names in enumerate(plates)
        ]
    }


def test_plate_sets_count_objects_by_name_key():
    assert plate_sets(plates(["Lid", "lid", "base"], ["knob"])) == {
        1: Counter({"lid": 2, "base": 1}),
        2: Counter({"knob": 1}),
    }


def test_identical_plates_pair_exactly():
    old = plate_sets(plates(["lid", "lid"], ["base"]))
    new = plate_sets(plates(["lid", "lid"], ["base"]))
    result = pair_plates(old, new)
    assert result.pairs == {1: 1, 2: 2}
    assert result.ambiguous == {} and result.vanished == [] and result.added == []


def test_single_plate_each_side_always_pairs():
    result = pair_plates({0: Counter({"lid": 4})}, {0: Counter({"cap": 6})})
    assert result.pairs == {0: 0}


def test_swapped_plates_pair_by_content():
    old = plate_sets(plates(["lid", "lid"], ["base"]))
    new = plate_sets(plates(["base"], ["lid", "lid"]))
    assert pair_plates(old, new).pairs == {1: 2, 2: 1}


def test_two_equal_candidates_are_ambiguous():
    old = plate_sets(plates(["lid", "lid"], ["knob"]))
    new = plate_sets(plates(["lid", "lid", "lid"], ["lid", "lid", "lid"], ["knob"]))
    result = pair_plates(old, new)
    assert result.pairs == {2: 3}
    assert result.ambiguous == {1: [1, 2]}
    assert result.vanished == []
    assert result.added == []


def test_below_half_similarity_is_unpaired():
    old = plate_sets(plates(["lid"], ["base", "base", "base", "base"]))
    new = plate_sets(plates(["lid"], ["base", "rim", "rim", "rim", "rim"]))
    result = pair_plates(old, new)
    assert result.pairs == {1: 1}
    assert result.vanished == [2]
    assert result.added == [2]


def test_forced_pair_resolves_ambiguity():
    old = plate_sets(plates(["lid", "lid"], ["knob"]))
    new = plate_sets(plates(["lid", "lid", "lid"], ["lid", "lid", "lid"], ["knob"]))
    result = pair_plates(old, new, forced={1: 2})
    assert result.pairs == {1: 2, 2: 3}
    assert result.ambiguous == {}
    assert result.added == [1]


def test_forced_none_leaves_the_plate_unpaired():
    old = plate_sets(plates(["lid", "lid"], ["knob"]))
    new = plate_sets(plates(["lid", "lid", "lid"], ["lid", "lid", "lid"], ["knob"]))
    result = pair_plates(old, new, forced={1: None})
    assert result.pairs == {2: 3}
    assert result.vanished == [1]
    assert result.added == [1, 2]


def test_forced_pair_on_a_taken_plate_is_refused():
    old = plate_sets(plates(["lid"], ["knob"]))
    new = plate_sets(plates(["lid"], ["knob"]))
    with pytest.raises(ValueError):
        pair_plates(old, new, forced={1: 2, 2: 2})


def test_rename_proposed_for_same_count_only():
    diff = part_diff(Counter({"lid": 4, "base": 1}), Counter({"lid_v2": 4, "base": 1}))
    assert diff.renames == [("lid", "lid_v2")]
    assert diff.same == {"base": 1}
    assert diff.vanished == {"lid": 4} and diff.added == {"lid_v2": 4}

    other = part_diff(Counter({"lid": 4}), Counter({"lid_v2": 3}))
    assert other.renames == []


def test_rename_not_proposed_when_two_names_share_the_count():
    diff = part_diff(Counter({"lid": 2, "cap": 2}), Counter({"lid_v2": 2, "cap_v2": 2}))
    assert diff.renames == []


def test_count_changed_is_reported():
    diff = part_diff(Counter({"lid": 4}), Counter({"lid": 6}))
    assert diff.count_changed == {"lid": (4, 6)}
    assert diff.same == {} and diff.renames == []


def test_names_compare_by_name_key():
    old = plate_sets(plates(["Кришка", "Кришка"]))
    new = plate_sets(plates(["КРИШКА", "кришка"]))
    assert old == new
    assert part_diff(old[0], new[0]).same == {"кришка": 2}
