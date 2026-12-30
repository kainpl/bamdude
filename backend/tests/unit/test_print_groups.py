"""What divides an order's parts into projects, and what of a plate differs from what was asked
(spec drukarmy-prepare §1–§2)."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from backend.app.schemas.product import PartPrintParams
from backend.app.services.print_groups import Plate, asks, differences, first_choice, params_of, share, worst


def same(one: dict | None, other: dict | None, *, with_materials: bool = True) -> bool:
    return asks(one, with_materials=with_materials) == asks(other, with_materials=with_materials)


def test_not_said_is_a_value():
    assert not same({}, {"layer_height": 0.2})
    assert not same({"layer_height": 0.2}, {"layer_height": 0.2, "supports": False})
    assert same(None, {}) and same({"layer_height": 0.2}, {"layer_height": 0.20})
    assert same({"wall_loops": 3}, {"wall_loops": 3, "top_layers": None})


@pytest.mark.parametrize(
    "said",
    [
        {"layer_height": 0.3},
        {"wall_loops": 3},
        {"top_layers": 3},
        {"bottom_layers": 3},
        {"infill_percent": 15},
        {"infill_type": "gyroid"},
        {"supports": True},
        {"materials": ["PLA"]},
        {"nozzles": ["0.4"]},
        {"color": "чорний"},
    ],
)
def test_each_of_them_divides(said):
    assert not same({}, said) and same(said, dict(said))


def test_an_unread_text_divides_as_text():
    assert not same({"unread": {"layer_height": "0.2-0.3"}}, {"unread": {"layer_height": "0.3-0.4"}})
    assert not same({"unread": {"layer_height": "0.2-0.3"}}, {})
    assert same({"unread": {"layer_height": "0.2-0.3"}}, {"unread": {"layer_height": " 0.2-0.3 "}})


def test_an_unknown_infill_is_known_by_its_number():
    def infill(number) -> dict:
        return {"source": {"from": "drukarmy", "raw": {"product_infill_type_id": number}}}

    assert same(infill(4), infill(4)) and not same(infill(4), infill(7)) and same(infill(None), {})
    assert not same(infill(4), {"infill_type": "Gyroid"})
    assert same({**infill(4), "infill_type": "Gyroid"}, {**infill(9), "infill_type": "gyroid"}), "a name is enough"
    assert params_of([infill(4)])[1] is True and params_of([{**infill(4), "infill_type": "Gyroid"}])[1] is False


def test_a_line_with_a_material_does_not_divide_by_materials():
    pla, petg = {"materials": ["PLA"], "wall_loops": 3}, {"materials": ["PETG"], "wall_loops": 3}
    assert not same(pla, petg) and same(pla, petg, with_materials=False)
    assert params_of([pla, petg])[0] == PartPrintParams(wall_loops=3), "what they do not share is not said"


def test_order_and_case_of_a_list_do_not_divide():
    assert same({"materials": ["PLA", "PETG"]}, {"materials": ["petg", " pla"]})
    assert same({"nozzles": ["0.4", "0.6"]}, {"nozzles": ["0.6", "0.4"]})


def test_time_weight_and_notes_do_not_divide():
    of_a_file = {
        "print_minutes": 90,
        "weight_g": 12.5,
        "supports_g": 1,
        "notes": "обережно",
        "unread": {"weight_g": "~"},
    }
    assert same({"wall_loops": 3}, {"wall_loops": 3, **of_a_file})
    assert params_of([{"wall_loops": 3, **of_a_file}])[0] == PartPrintParams(wall_loops=3)


def test_what_is_no_print_parameters_says_nothing():
    assert same({"wall_loops": "three"}, {}) and params_of([{"wall_loops": "three"}, None]) == (None, False)


@pytest.mark.parametrize(
    ("per", "said", "shares"),
    [
        (6, [4, 2], [4, 2]),
        (12, [4, 2], [8, 4]),
        (5, [4, 2], [5, 0]),
        (3, [6], [3]),
        (2, [], []),
        (2, [0, 0], [2, 0]),
    ],
    ids=["as said", "twice", "another sum", "one file", "none", "said nothing"],
)
def test_files_share_as_drukarmy_says(per, said, shares):
    assert share(per, said) == shares


def test_the_readers_own_file_then_the_shared_then_the_newest():
    def file(number: int, owner: int | None, day: int):
        return SimpleNamespace(id=number, created_by_id=owner, created_at=datetime(2026, 5, day))

    mine, shared, theirs, newer = file(1, 7, 1), file(2, None, 2), file(3, 8, 3), file(4, 9, 4)
    assert first_choice([theirs, shared, mine], 7) is mine
    assert first_choice([theirs, shared], 7) is shared
    assert first_choice([newer, theirs], 7) is newer and first_choice([theirs, newer], None) is newer
    assert first_choice([], 7) is None


def test_the_worst_of_the_parts():
    assert worst(["sliced", "assembled"]) == "assembled"
    assert worst(["sliced", "no_plate", "assembled"]) == "no_plate"
    assert worst(["sliced"]) == "sliced"


def test_what_a_plate_was_not_asked():
    asked = PartPrintParams(layer_height=0.2, materials=["PLA", "petg"])
    at = datetime(2026, 5, 2)

    def plate(layer=0.2, materials=("PETG",)):
        return Plate(layer=layer, materials=frozenset(materials), made_at=at)

    assert differences(plate(), asked, None, []) == {}
    assert differences(plate(layer=0.28), asked, None, []) == {"layer": 0.28}
    assert differences(plate(layer=None), asked, None, []) == {}, "nothing known is nothing to say"
    assert differences(plate(materials=("ABS",)), asked, None, []) == {"materials": ["ABS"]}
    assert differences(plate(materials=("ABS", "PLA")), asked, None, []) == {}
    assert differences(plate(materials=()), asked, None, []) == {}
    assert differences(plate(materials=("ABS",)), asked, "ABS", []) == {}, "the line has chosen"
    assert differences(plate(materials=("ABS",)), PartPrintParams(), None, []) == {}
    assert differences(plate(), asked, None, [datetime(2026, 5, 3)]) == {"outdated": True}
    assert differences(plate(), asked, None, [datetime(2026, 5, 1)]) == {}
    assert differences(plate(layer=0.28), None, None, []) == {}
