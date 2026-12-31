"""How DrukArmy's list differs from what an order was made of (spec drukarmy-files, §3 «Як дізнатися»)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from backend.app.schemas.drukarmy import DrukArmyText
from backend.app.services.drukarmy_lists import Change, Was, changes, digest
from backend.app.services.drukarmy_reading import SpecFile
from backend.app.services.library_file_preparation import Held

SET = (Held("кришка", "Кришка", 4), Held("корпус", "Корпус", 1))


def made(at: int) -> datetime:
    return datetime(2026, 5, 1, 10, at)


def params(infill: str | None = "гіроїд", number: int | None = 7, **said) -> dict:
    said = {"layer_height": 0.2, "infill_type": infill, "materials": ["PETG"], **said}
    raw = {"product_infill_type_id": number}
    return {
        **{name: value for name, value in said.items() if value is not None},
        "source": {"from": "drukarmy", "updated_at": "2026-05-01", "raw": raw},
    }


def was(number: int, name: str, qty: int = 1, **more) -> Was:
    return Was(number, made(number), name, name, qty, **{"params": params(), **more})


def now(at: int, name: str, qty: int = 1, **more) -> SpecFile:
    said = {"updated_at": made(at), "title": DrukArmyText(), "size": 1, "url": "https://x/?sig=SECRET"}
    return SpecFile(made(at), da_name=name, qty=qty, **{**said, "printable": True, "params": params(), **more})


def told(before: list[Was], listed: list[SpecFile] | None, contents: dict | None = None) -> list[tuple]:
    return [(one.kind, one.name, one.was, one.now) for one in changes(before, listed, contents or {})]


def test_the_five_kinds():
    before = [
        was(1, "стара.stl", 2),
        was(2, "втулка.stl", 4),
        was(3, "кришка.stl"),
        was(4, "набір.3mf", contents=SET),
        was(5, "та сама.stl"),
    ]
    thinner = params(layer_height=0.1)
    listed = [
        now(2, "втулка.stl", 6),
        now(3, "кришка.stl", params=thinner),
        now(4, "набір.3mf"),
        now(5, "та сама.stl"),
        now(6, "нова.stl", 3),
    ]
    held = {4: (Held("кришка", "Кришка", 6), Held("корпус", "Корпус", 1), Held("втулка", "Втулка", 2))}
    assert told(before, listed, held) == [
        ("added", "нова.stl", None, 3),
        ("removed", "стара.stl", 2, None),
        ("count", "втулка.stl", 4, 6),
        ("params", "кришка.stl", params(), thinner),
        ("contents", "набір.3mf", [["Кришка", 4], ["Корпус", 1]], [["Кришка", 6], ["Корпус", 1], ["Втулка", 2]]),
    ]
    assert [one.file_id for one in changes(before, listed, held)] == [None, 1, 2, 3, 4]


def test_a_renamed_file_is_the_same_file():
    assert told([was(1, "a.stl")], [now(1, "b.stl")]) == []
    # And what it is called is said as the library calls it.
    assert told([was(1, "a.stl")], [now(1, "b.stl", 2)]) == [("count", "a.stl", 1, 2)]
    # Of two that came at one moment nobody knows which is which.
    two = [replace(was(1, "a.stl"), file_id=1), replace(was(1, "b.stl"), file_id=2)]
    listed = [now(1, "c.stl"), now(1, "d.stl")]
    assert [kind for kind, *_ in told(two, listed)] == ["added", "added", "removed", "removed"]


def test_a_file_listed_twice_is_counted_together():
    assert told([was(1, "a.stl", 3)], [now(1, "a.stl", 1), now(1, "a.stl", 2)]) == []
    assert told([], [now(1, "a.stl", 1), now(1, "a.stl", 2)]) == [("added", "a.stl", None, 3)]


def test_a_file_the_order_let_go_is_new_when_it_is_back():
    let_go = was(1, "a.stl", 0)
    assert told([let_go], [now(2, "b.stl")]) == [("added", "b.stl", None, 1)]
    (back,) = changes([let_go], [now(1, "a.stl", 2)], {})
    assert (back.kind, back.file_id, back.now) == ("added", 1, 2)


def test_typed_parameters_are_no_change():
    thinner = now(1, "a.stl", params=params(layer_height=0.1))
    assert [kind for kind, *_ in told([was(1, "a.stl")], [thinner])] == ["params"]
    assert told([was(1, "a.stl", keeps_params=True)], [thinner]) == []


@pytest.mark.parametrize(
    "said",
    [
        params(infill=None),  # the card with the word did not come
        params(infill="gyroid"),
        params(print_minutes=99, weight_g=5.5),  # an estimate of the piece
        params(materials=["petg"]),
    ],
)
def test_the_same_said_in_other_words_is_no_change(said):
    assert told([was(1, "a.stl")], [now(1, "a.stl", params=said)]) == []


def test_another_infill_or_note_is_one():
    for said in (params(number=8), params(notes="друкувати боком")):
        assert [kind for kind, *_ in told([was(1, "a.stl")], [now(1, "a.stl", params=said)])] == ["params"]


def test_new_contents_only_once_the_version_is_loaded():
    before, listed = [was(1, "набір.3mf", contents=SET)], [now(1, "набір.3mf", updated_at=made(50))]
    assert told(before, listed) == []
    assert told(before, listed, {1: None}) == []
    assert told(before, listed, {1: tuple(reversed(SET))}) == []  # another version that holds the same
    assert [kind for kind, *_ in told(before, listed, {1: SET[:1]})] == ["contents"]


def test_an_object_is_called_as_the_part_made_of_it():
    # A slicer names an object by its file; the block and the product say «Кришка».
    before, holds = (Held("кришка.stl", "Кришка.stl", 4),), (Held("кришка.stl", "Кришка.stl", 6),)
    listed = [now(1, "набір.3mf")]
    said = told([was(1, "набір.3mf", contents=before)], listed, {1: holds})
    assert said == [("contents", "набір.3mf", [["Кришка", 4]], [["Кришка", 6]])]


def test_contents_that_cannot_be_read_are_no_change():
    assert told([was(1, "набір.3mf", contents=SET)], [now(1, "набір.3mf")], {1: ()}) == []
    # And of a file the order has as one part nobody compares any.
    assert told([was(1, "набір.3mf")], [now(1, "набір.3mf")], {1: SET}) == []


def test_added_and_removed_again_is_nothing():
    assert told([was(1, "a.stl")], [now(1, "a.stl")]) == []


@pytest.mark.parametrize("listed", [None, []])
def test_an_empty_or_a_closed_list_says_nothing(listed):
    assert told([was(1, "a.stl")], listed) == []


def test_the_digest_is_of_the_changes_not_of_their_order():
    before = [was(1, "a.stl", 2), was(2, "b.stl")]
    listed = [now(1, "a.stl", 3), now(2, "b.stl", 4)]
    one, other = changes(before, listed, {}), changes(before[::-1], listed[::-1], {})
    assert digest(one) == digest(other) and {entry.id for entry in one} == {entry.id for entry in other}
    # Another link and another size are the same state; another count is not.
    signed_anew = [replace(file, url="https://x/?sig=OTHER", size=9) for file in listed]
    assert digest(changes(before, signed_anew, {})) == digest(one)
    assert digest(changes(before, [listed[0], now(2, "b.stl", 5)], {})) != digest(one)
    assert "SECRET" not in repr(one) and all(isinstance(entry, Change) for entry in one)
