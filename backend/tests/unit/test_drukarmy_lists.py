"""What a DrukArmy file list asks for per unit (spec drukarmy-files, §2 «Без подвійного рахунку»)."""

from __future__ import annotations

from datetime import datetime

from backend.app.services.drukarmy_lists import Counted, Listed, counted, version_key
from backend.app.services.library_file_preparation import Held


def model(number: int, name: str, qty: int = 1) -> Listed:
    return Listed(number, qty, frozenset({name}), None)


def ready(number: int, qty: int = 1, **copies: int) -> Listed:
    return Listed(number, qty, frozenset(), tuple(Held(key, key, n) for key, n in copies.items()))


def whole(count: int) -> Counted:
    return Counted(whole=count)


def test_the_file_count_multiplies():
    assert counted([ready(1, 2, lid=4, body=1)]) == {1: Counted(objects={"lid": 8, "body": 2})}


def test_a_model_outweighs_the_object():
    told = counted([ready(1, lid=4, body=1), model(2, "lid.stl", 4)])
    assert told == {1: Counted(objects={"body": 1}, by_model=frozenset({"lid"})), 2: whole(4)}


def test_with_and_without_the_ending():
    for name, key in (("Кришка.STL", "кришка"), ("кришка.stl", "кришка.stl"), ("кришка", "кришка.stl")):
        held = Listed(1, 1, frozenset(), (Held(key, key, 4),))
        assert counted([held, model(2, name)])[1].by_model == {key}, (name, key)
    # Two files that differ by the ending alone are two files.
    other = Listed(1, 1, frozenset(), (Held("кришка.step", "кришка.step", 4),))
    assert counted([other, model(2, "кришка.stl")])[1] == Counted(objects={"кришка.step": 4})


def test_a_name_that_was_changed_there_covers_too():
    named = Listed(2, 4, frozenset({"кришка_v2.stl", "кришка.stl"}), None)
    assert counted([ready(1, кришка=4), named])[1] == Counted(by_model=frozenset({"кришка"}))


def test_equal_contents_count_once():
    told = counted([ready(1, 2, a=1), ready(2, 1, a=2), ready(3, 1, a=1)])
    assert told == {1: Counted(objects={"a": 2}), 2: Counted(same_as=1), 3: Counted(objects={"a": 1})}


def test_whole_files_are_compared_not_what_the_models_left():
    told = counted([ready(1, a=1, lid=1), ready(2, a=1, lid=2), model(3, "lid.stl")])
    assert (told[1].objects, told[2].objects, told[2].same_as) == ({"a": 1}, {"a": 1}, None)


def test_different_contents_add_up():
    told = counted([ready(1, a=1), ready(2, a=1, b=1)])
    assert (told[1].objects, told[2].objects) == ({"a": 1}, {"a": 1, "b": 1})


def test_a_file_listed_twice_is_one_file():
    assert counted([ready(1, a=1), model(2, "x.stl", 2), ready(1, a=1), model(2, "x.stl", 1)]) == {
        1: Counted(objects={"a": 2}),
        2: whole(3),
    }
    assert counted([ready(1, a=1), ready(2, a=2), ready(1, a=1)])[2].same_as == 1


def test_an_unread_3mf_is_one_whole():
    unread = [Listed(number, 2, frozenset(), contents) for number, contents in ((1, None), (2, ()), (3, ()))]
    assert counted(unread) == {1: whole(2), 2: whole(2), 3: whole(2)}


def test_a_version_is_its_moment():
    assert version_key(datetime(2026, 12, 31, 9, 5, 7)) == "2026-12-31T09:05:07"
