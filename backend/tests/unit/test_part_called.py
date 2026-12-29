"""One rule says which part a name is, for a take of DrukArmy and for a merge of two products alike."""

from __future__ import annotations

import pytest

from backend.app.models.product import ProductPart
from backend.app.services.product_composition import part_called


def parts(*keys: str | tuple[str, ...]) -> list[ProductPart]:
    """Each is a key, or a key and its aliases."""
    rows = [(key,) if isinstance(key, str) else key for key in keys]
    return [ProductPart(name=known[0], name_key=known[0], aliases=list(known)) for known in rows]


@pytest.mark.parametrize(
    ("part", "name"),
    [
        ("lid.stl", "lid.stl"),
        ("lid", "lid.stl"),  # a slicer may leave the ending out
        ("lid.stl", "lid"),
        ("57872_lid.stl", "lid.stl"),  # saved from DrukArmy's site
        ("lid.stl", "57872_lid.stl"),
        ("57872_lid.stl", "61000_lid"),
        (("кришка", "lid.stl"), "lid.stl"),
    ],
)
def test_it_is_the_part(part, name):
    known = parts(part, "корпус.stl")
    assert part_called(known, [name]) is known[0]


@pytest.mark.parametrize(
    ("part", "name"),
    [
        ("12_lid", "lid"),  # two digits are a size
        ("lid.stl", "lid.step"),
        ("lid", "lid2"),
        ("flask_1", "flask_1.5"),  # that is no ending
        ("lid", ""),
    ],
)
def test_it_is_another_part(part, name):
    assert part_called(parts(part), [name]) is None


def test_of_several_none_is_guessed():
    assert part_called(parts("57872_lid", "61000_lid"), ["lid"]) is None
    assert part_called(parts("lid", "cap"), ["lid", "cap"]) is None


def test_the_exact_name_wins():
    known = parts("57872_lid.stl", "lid.stl")
    assert part_called(known, ["lid.stl"]) is known[1]


def test_any_of_the_names_will_do():
    known = parts("lid.stl")
    assert part_called(known, ["кришка", "57872_lid.stl"]) is known[0]
